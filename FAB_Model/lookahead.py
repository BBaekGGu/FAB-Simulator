"""Rule-based look-ahead dispatching (method B) for selected table tool groups.

When a tool can accept work, waiting lots and lots expected soon are compared by
projecting the known lots onto the group's tools. Choosing an expected lot holds
the tool for it. Only the next job is decided; no future schedule is published.

Estimates use observable state and distribution means. Sampled transport times,
sampled repair times, future failure times and lot random streams are never read.
"""
from collections import Counter
from dataclasses import dataclass
import heapq

import salabim as sim

HOUR = 3600.0
EPS = 1e-6


def expected_remaining(distribution, mean, offset, elapsed):
    """Mean time left of a duration that has already lasted ``elapsed`` seconds."""
    kind = (distribution or "constant").strip().lower()  # as in route.sample
    if kind == "exponential":
        return mean  # memoryless
    spread = offset if kind == "uniform" else 0.0
    return max(0.0, (max(mean - spread, elapsed) + mean + spread) / 2 - elapsed)


@dataclass
class Candidate:
    lot: object
    step: object
    arrival: float       # queue entry (past) or expected arrival (future)
    waiting: bool
    duration: float      # loading + processing + unloading, without setup
    deadline: float | None
    remaining: float     # mean processing time from this step to route end


@dataclass
class Hold:
    lot_id: str
    since: float
    expiry: float
    step: int | None = None


class HoldTimer(sim.Component):
    def setup(self, controller, eq, hold, expiry):
        self.controller, self.eq, self.hold_record, self.expiry = controller, eq, hold, expiry

    def process(self):
        # Same-time arrivals (default priority 0) are seen before the hold expires.
        yield self.hold(till=self.expiry, priority=9)
        self.controller.expire(self.eq, self.hold_record, self.expiry)


class LookaheadController:
    def __init__(self, model):
        self.model, self.config = model, model.config
        self.holds, self.wait_since, self.expired = {}, {}, set()
        self.stats = {}
        self.sources = {}
        for name in self.config.lookahead_groups:
            group = model.data.groups.get(name)
            if group is None:
                raise ValueError(f"Unknown look-ahead tool group: {name}")
            if group.virtual or group.kind != "table":
                raise ValueError(f"Look-ahead currently supports physical table tool groups only: {name}")
            self.stats[name] = Counter()
            self.sources[name] = {a.toolgroup for route in model.data.routes.values()
                                  for a, b in zip(route.steps, route.steps[1:])
                                  if b.toolgroup == name and b.sampling_probability >= 100
                                  and not model.data.groups[a.toolgroup].virtual}

    # ---- observable estimates -------------------------------------------------
    def expected_down(self, eq):
        """Expected remaining outage from distributions, never the sampled repair time."""
        if not eq.down:
            return 0.0
        manager, now = eq.maintenance_manager, self.model.now
        if manager is None:
            window = next((end for start, end, _ in eq.pm_calendar.windows if start <= now < end), None)
            if window is not None:
                return window - now
            return eq.maintenance.schedule.spec.mean if eq.maintenance else 0.0
        total = sum(source.spec.mean if kind == "failure" else duration
                    for kind, duration, _, source, _ in manager.pending)
        if manager.current is not None:
            distribution, mean, started = manager.current
            total += expected_remaining(distribution, mean, 0.0, now - started)
        return total

    def job_remaining(self, job, until_processing_end=False):
        """Expected remaining occupation of a running job, including an outage."""
        m, eq, step = self.model, job.eq, job.lots[0].step
        group = eq.group
        phases = [("SETUP", m.data.setup_parameters(eq, step)[1]), ("LOADING", group.loading),
                  ("PROCESSING", step.duration_from_raw(step.mean, sum(l.wafers for l in job.lots), group.kind)),
                  ("UNLOADING", group.unloading)]
        names = [name for name, _ in phases]
        total = self.expected_down(eq)
        index = names.index(job.phase) if job.phase in names else -1
        if index >= 0:
            clock = job.paused_at if job.paused_at is not None else m.now
            total += max(0.0, job.phase_duration - (clock - job.phase_started))
        last = names.index("PROCESSING") if until_processing_end else len(names) - 1
        return total + sum(duration for _, duration in phases[index + 1:last + 1])

    def transfer_estimate(self, group, origin_group, started=None):
        """Expected time left, given the distribution and the elapsed travel time."""
        kind, mean, offset = self.model.data.transport[(origin_group.location, group.location)]
        elapsed = 0.0 if started is None else self.model.now - started
        return expected_remaining(kind, mean, offset, elapsed)

    def tool_free_at(self, eq):
        m = self.model
        if eq.active:
            free = m.now + max(self.job_remaining(job) for job in eq.active)
        else:
            free = m.now + self.expected_down(eq)
        if eq.pending_pm and not eq.down:
            free += max(eq.pending_pm, key=lambda p: p.spec.interval).spec.mean
        return free

    # ---- candidates -----------------------------------------------------------
    def candidate(self, lot, index, arrival, waiting, deadline):
        m, step = self.model, lot.route.steps[index]
        group = m.data.groups[step.toolgroup]
        m.remaining_time(lot)  # fills the shared route cache
        remaining = m._remaining_cache[(lot.route.name, lot.wafers)][index]
        duration = group.loading + step.duration_from_raw(step.mean, lot.wafers, group.kind) + group.unloading
        return Candidate(lot, step, arrival, waiting, duration, deadline, remaining)

    @staticmethod
    def active_deadline(lot, number):
        active = lot.active_cqts.get(number)
        return active[0] + active[1] if active else None

    def candidates(self, group):
        m = self.model
        found = [self.candidate(lot, lot.index, lot.queue_time, True,
                                self.active_deadline(lot, lot.step.number)) for lot in group.queue]
        limit = m.now + self.config.lookahead_horizon

        def add(lot, index, arrival, deadline):
            step = lot.route.steps[index]
            # Dedicated steps are left to normal dispatching after arrival.
            if arrival <= limit and lot.route.dedication_anchor.get(step.number) is None:
                found.append(self.candidate(lot, index, arrival, False, deadline))

        for lot, name, started in m.transport.in_transit.values():
            if name == group.name:
                arrival = m.now + self.transfer_estimate(group, lot.location.group, started)
                add(lot, lot.index, arrival, self.active_deadline(lot, lot.step.number))
        for source in sorted(self.sources[group.name]):
            source_group = m.data.groups[source]
            for eq in source_group.equipment:
                for job in eq.active:
                    for lot in job.lots:
                        index = lot.index + 1
                        if index >= len(lot.route.steps):
                            continue
                        step = lot.route.steps[index]
                        if step.toolgroup != group.name or step.sampling_probability < 100:
                            continue
                        arrival = m.now + self.job_remaining(job) + self.transfer_estimate(group, source_group)
                        deadline = self.active_deadline(lot, step.number)
                        if job.phase != "UNLOADING" and lot.step.cqt_target == step.number:
                            deadline = m.now + self.job_remaining(job, True) + lot.step.cqt_limit
                        add(lot, index, arrival, deadline)
        return found

    # ---- cost comparison ------------------------------------------------------
    def cost(self, first, eq, setup, pool, free):
        """Project the same known lots for every option; lower is better."""
        now, loading = self.model.now, eq.group.loading
        order = sorted((c for c in pool if c is not first),
                       key=lambda c: (c.deadline is None, c.deadline or 0.0, c.lot.due_time_sec, c.lot.lot_id))
        violations = tardy = waited = 0.0

        def place(c, start, extra=0.0):
            nonlocal violations, tardy, waited
            if c.deadline is not None and start + extra + loading > c.deadline + EPS:
                violations += 1
            tardy += max(0.0, start + extra + loading + c.remaining - c.lot.due_time_sec) / HOUR
            waited += (start - max(now, c.arrival)) / HOUR

        start = max(now, first.arrival)
        place(first, start, setup)
        tools = [(t, i) for i, t in enumerate([start + setup + first.duration, *free])]
        heapq.heapify(tools)
        while order:
            t, i = heapq.heappop(tools)
            c = next((c for c in order if c.arrival <= t + EPS), None)
            if c is None:
                c = min(order, key=lambda c: (c.arrival, c.lot.lot_id))
                t = c.arrival
            order.remove(c)
            place(c, t)
            heapq.heappush(tools, (t + c.duration, i))
        cfg = self.config
        return (cfg.lookahead_cqt_weight * violations + cfg.lookahead_tardiness_weight * tardy
                + cfg.lookahead_waiting_weight * waited)

    @staticmethod
    def shortlist(options):
        """Bound the comparisons when the queue is long; keep every urgency type."""
        if len(options) <= 12:
            return options
        keys = (lambda c: (c.deadline is None, c.deadline or 0.0), lambda c: c.lot.due_time_sec,
                lambda c: c.arrival, lambda c: c.duration)
        chosen = {}
        for key in keys:
            for c in sorted(options, key=lambda c: (key(c), c.lot.lot_id))[:5]:
                chosen[c.lot.lot_id] = c
        return list(chosen.values())

    def choose(self, group, eq, pool, reserved_free):
        m, cfg, now = self.model, self.config, self.model.now
        setups = {id(c): m.data.setup_parameters(eq, c.step)[1] for c in pool}

        def fits(c):
            start = max(now, c.arrival)
            return eq.pm_calendar.next_slot(start, setups[id(c)] + c.duration) <= start + 1e-9

        ready = [c for c in pool if c.waiting and m.dispatcher.eligible(c.lot, eq) and fits(c)]
        if not ready:
            return None
        oldest = min(ready, key=lambda c: (c.arrival, c.lot.lot_id))
        if now - oldest.arrival >= cfg.lookahead_max_wait:
            self.stats[group.name]["aged_starts"] += 1
            return oldest, setups[id(oldest)]
        options = self.shortlist(ready)
        wait_until = self.wait_since.get(eq.eqp_id, now) + cfg.lookahead_horizon
        if cfg.lookahead_wait and now < wait_until:
            options = options + self.shortlist([
                c for c in pool if not c.waiting and c.arrival <= wait_until and fits(c)
                and (c.lot.lot_id, c.step.number) not in self.expired])
        free = [reserved_free.get(e.eqp_id, None) or (now if e.available else self.tool_free_at(e))
                for e in group.equipment if e is not eq]
        best = min(options, key=lambda c: (round(self.cost(c, eq, setups[id(c)], pool, free), 9),
                                           not c.waiting, c.lot.due_time_sec, c.lot.lot_id))
        return best, setups[id(best)]

    # ---- execution ------------------------------------------------------------
    def dispatch(self, group):
        m = self.model
        decided, new_holds, reserved_free = set(), {}, {}
        pool = self.candidates(group) if group.queue else []
        while group.queue:
            tools = [eq for eq in group.equipment if eq.available and eq.eqp_id not in decided]
            if not tools:
                break
            eq = min(tools, key=lambda e: (e.eqp_id not in self.holds, e.eqp_id))
            choice = self.choose(group, eq, pool, reserved_free)
            decided.add(eq.eqp_id)
            if choice is None:
                continue
            c, setup = choice
            pool = [other for other in pool if other is not c]
            if c.waiting:
                held = self.holds.get(eq.eqp_id)
                self.end_hold(eq, "reserved_lot_started" if held and held.lot_id == c.lot.lot_id else "other_lot_started")
                self.wait_since.pop(eq.eqp_id, None)
                self.stats[group.name]["starts"] += 1
                m.dispatch_selector.version += 1
                m.start_assignment(group, eq, [c.lot], m.now + setup + c.duration)
            else:
                new_holds[eq.eqp_id] = c
                reserved_free[eq.eqp_id] = c.arrival + setup + c.duration
        for eq in group.equipment:
            c = new_holds.get(eq.eqp_id)
            if c is not None:
                self.keep_hold(eq, c)
            elif eq.eqp_id in self.holds:
                self.end_hold(eq, "released")
                self.wait_since.pop(eq.eqp_id, None)

    def keep_hold(self, eq, c):
        m, hold = self.model, self.holds.get(eq.eqp_id)
        since = self.wait_since.setdefault(eq.eqp_id, m.now)
        expiry = min(c.arrival + self.config.lookahead_grace, since + self.config.lookahead_horizon)
        if hold is not None and hold.lot_id != c.lot.lot_id:
            self.end_hold(eq, "reserved_other_lot")
            hold = None
        if hold is None:
            hold = self.holds[eq.eqp_id] = Hold(c.lot.lot_id, m.now, expiry)
            hold.step = c.step.number
            self.stats[eq.group.name]["holds"] += 1
            m.logger.emit(m.now, "HOLD_START", eq=eq, value=c.arrival - m.now,
                          reserved_lot=c.lot.lot_id, expiry=expiry)
        elif abs(hold.expiry - expiry) <= EPS:
            return
        hold.expiry = expiry
        HoldTimer(controller=self, eq=eq, hold=hold, expiry=expiry, env=m.env)

    def end_hold(self, eq, reason):
        hold = self.holds.pop(eq.eqp_id, None)
        if hold is not None:
            m, stats = self.model, self.stats[eq.group.name]
            stats["hold_seconds"] += m.now - hold.since
            stats["end_" + reason] += 1
            m.logger.emit(m.now, "HOLD_END", eq=eq, value=m.now - hold.since,
                          reserved_lot=hold.lot_id, reason=reason)

    def expire(self, eq, hold, expiry):
        if self.holds.get(eq.eqp_id) is not hold or hold.expiry != expiry:
            return  # superseded by a newer decision
        self.expired.add((hold.lot_id, hold.step))
        self.end_hold(eq, "expired")
        self.model.dispatch(eq.group)

    def tool_state_changed(self, eq):
        """An outage started or ended: drop its hold and revisit affected holds."""
        if eq.down and eq.eqp_id in self.holds:
            self.end_hold(eq, "tool_down")
            self.wait_since.pop(eq.eqp_id, None)
            self.model.dispatch(eq.group)
        for name, sources in self.sources.items():
            group = self.model.data.groups[name]
            if eq.group.name in sources and any(e.eqp_id in self.holds for e in group.equipment):
                self.model.dispatch(group)

    def period_rows(self, base):
        fields = ("starts", "aged_starts", "holds", "hold_seconds", "end_reserved_lot_started",
                  "end_other_lot_started", "end_reserved_other_lot", "end_released", "end_expired", "end_tool_down")
        rows = [{**base, "toolgroup": name, **{f: stats[f] for f in fields}} for name, stats in self.stats.items()]
        for stats in self.stats.values():
            stats.clear()
        return rows
