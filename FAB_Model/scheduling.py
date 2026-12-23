"""Immediate equipment assignment and fixed-PM calendars, in seconds.

Only lots currently waiting are selected; no future schedule is built.
"""
from bisect import bisect_right
from FAB_Model.dispatch_policy import POLICIES


class FixedPMCalendar:
    """Absolute calendar windows derived from FOA, interval and mean duration.

    Overlapping windows are unioned; their underlying names are retained. This is
    an explicit concurrent-PM assumption, not a claim about real equipment.
    """
    def __init__(self, eq, specs, until):
        windows = []
        for spec in specs:
            if spec.counter or not spec.applies(eq.group) or spec.mean <= 0:
                continue
            if spec.first_distribution.lower() != "constant":
                raise ValueError(f"Fixed calendar PM requires constant first time: {spec.name}")
            first = spec.first * eq.ordinal / eq.group.count
            start = first
            while start < until:
                windows.append((start, start + spec.mean, spec.name))
                start += spec.interval
        merged = []
        for start, end, name in sorted(windows):
            if merged and start <= merged[-1][1]:
                old = merged[-1]
                merged[-1] = (old[0], max(old[1], end), old[2] + (name,))
            else:
                merged.append((start, end, (name,)))
        self.windows = merged
        self.starts = [v[0] for v in merged]

    def next_slot(self, start, duration):
        """First non-preemptive slot that does not intersect a fixed PM."""
        i = max(0, bisect_right(self.starts, start) - 1)
        while i < len(self.windows):
            a, b, _ = self.windows[i]
            if b <= start:
                i += 1
            elif start + duration <= a:
                break
            else:
                start = b
                i += 1
        return start

    def fits(self, now, duration):
        return self.next_slot(now, duration) <= now + 1e-9


class DispatchSelector:
    """Select one currently feasible lot/equipment assignment at a time."""

    def __init__(self, model):
        self.model = model
        self.version = 0
        self.plans = {}

    def rank(self, lot, eq, *, wafers=None):
        return POLICIES[self.model.config.policy](self.model, lot, eq, wafers)

    def choose_immediate(self, group):
        """Choose one executable immediate assignment, without a future plan."""
        m, now = self.model, self.model.now
        available = [eq for eq in group.equipment if eq.available]
        if not available or not group.queue:
            return None

        best = None
        for eq in available:
            # SPTSSU depends on this particular machine's current setup.
            ordered = sorted(group.queue, key=lambda lot: self.rank(lot, eq))
            eligible = [lot for lot in ordered if m.dispatcher.eligible(lot, eq)
                        and m.dispatcher.pipeline_eligible(lot, eq)]
            for first in eligible:
                lots = [first]
                if group.kind == "batch":
                    compatible = [lot for lot in eligible if m.batch_key(lot) == m.batch_key(first)]
                    lots = m.dispatcher.form_batch(first, compatible)
                    if not lots:
                        continue
                setup_s = m.data.setup_parameters(eq, first.step)[1]
                p = first.step.duration_from_raw(first.step.mean, sum(l.wafers for l in lots), group.kind)
                duration = setup_s + group.loading + p + group.unloading
                if not eq.pm_calendar.fits(now, duration):
                    continue
                choice_rank = (self.rank(lots[0], eq, wafers=sum(l.wafers for l in lots))
                               if m.config.policy == "sptssu" else self.rank(first, eq))
                choice = (choice_rank, eq.eqp_id, eq, lots, setup_s, p)
                if best is None or choice[:2] < best[:2]:
                    best = choice
                if m.config.policy != "sptssu" or group.kind != "batch":
                    break
        if best is None:
            return None
        _, _, eq, lots, setup_s, p = best
        entry = {"equipment": eq.eqp_id, "toolgroup": group.name,
                 "lot_ids": [lot.lot_id for lot in lots], "step": lots[0].step.number,
                 "start": now, "process_start": now + setup_s + group.loading,
                 "process_end": now + setup_s + group.loading + p,
                 "end": now + setup_s + group.loading + p + group.unloading}
        self.version += 1
        result = {"version": self.version, "created": now, "toolgroup": group.name,
                  "policy": m.config.policy, "assignments": [entry],
                  "method": "immediate_dispatch", "solver_status": "not_requested",
                  "solve_seconds": 0.0, "unplanned_waiting": len(group.queue) - len(lots),
                  "scope": "immediate assignment only; no future schedule"}
        self.plans[group.name] = result
        if getattr(m, "live_trace", None):
            m.live_trace.record_plan(result)
        return entry

