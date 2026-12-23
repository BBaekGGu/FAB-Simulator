"""Event-driven salabim processes; no fixed-time polling of equipment queues."""
import salabim as sim
import sys
from FAB_Model.lot import Lot, Batch
from FAB_Model.route import sample


class LotRelease(sim.Component):
    def setup(self, model, specs):
        self.model, self.specs = model, specs

    def process(self):
        m = self.model
        # One generator for all dated one-off releases avoids hundreds of thousands
        # of resident salabim Components for the LVHM variable due-date scenario.
        for spec in self.specs:
            start = (spec.start - m.data.epoch).total_seconds()
            if start >= m.config.duration:
                break
            yield self.hold(till=start)
            while True:
                for _ in range(spec.count):
                    if m.config.max_lots is not None and m.released >= m.config.max_lots:
                        return
                    m.released += 1
                    route = m.data.routes[spec.route]
                    lot = Lot(f"L{m.released:08d}", spec.product, route, spec.wafers,
                        spec.priority, spec.super_hot, m.now,
                        m.now + (spec.due - spec.start).total_seconds())
                    # Common random numbers: per-lot streams keep sampling and
                    # V1 transport draws independent of the dispatching policy.
                    lot.rng_route = m.substream("route", lot.lot_id)
                    lot.rng_transport = m.substream("transport", lot.lot_id)
                    m.lots[lot.lot_id] = lot
                    m.logger.lot(lot)
                    m.logger.emit(m.now, "LOT_RELEASE", lot, lot_type=spec.lot_type)
                    LotFlow(model=m, lot=lot, env=m.env)
                if spec.interval is None:
                    break
                delta = sample(m.rng_release, spec.distribution, spec.interval)
                if m.now + delta >= m.config.duration:
                    return
                yield self.hold(delta)


class Dispatch(sim.Component):
    def setup(self, model, group):
        self.model, self.group = model, group

    def process(self):
        while True:
            self.group.dispatch_scheduled = False
            self.model.dispatch_now(self.group)
            # A dispatch can free an IN slot and request another pass while
            # this very worker is running. Do not discard that request when
            # passivating; coalesce it into a same-time follow-up pass.
            if self.group.dispatch_scheduled:
                yield self.hold(0, priority=10)
            else:
                yield self.passivate()


class LotFlow(sim.Component):
    def setup(self, model, lot):
        self.model, self.lot = model, lot
        lot.component = self

    def process(self):
        m, lot = self.model, self.lot
        m.transport.on_release(lot)
        while lot.index < len(lot.route.steps):
            step = lot.step
            if step.sampling_probability == 0 or (
                step.sampling_probability < 100 and lot.rng_route.uniform(0, 100) > step.sampling_probability):
                m.logger.emit(m.now, "STEP_SKIP", lot)
                # A skipped CQT target has no processing-start event to evaluate.
                if step.number in lot.active_cqts:
                    lot.active_cqts.pop(step.number)
                    m.logger.emit(m.now, "CQT_TARGET_SKIPPED", lot)
                lot.index += 1
                continue
            group = m.data.groups[step.toolgroup]
            if group.virtual:
                m.check_cqt(lot, None)
                m.logger.emit(m.now, "STEP_IN", lot, virtual=True)
                duration = step.duration_from_raw(step.mean, lot.wafers, "table")
                yield self.hold(duration)
                m.processing_end(lot, None)
                m.logger.emit(m.now, "STEP_OUT", lot, virtual=True)
                # Delay does not change the last physical location.
            else:
                yield from m.transport.to_group(self, lot, group)
                lot.queue_time = m.now
                lot.remaining_time = m.remaining_time(lot)
                group.queue.append(lot)
                m.logger.emit(m.now, "QUEUE_ENTER", lot, toolgroup=group.name)
                m.dispatch(group)
                yield self.passivate()
            lot.index += 1
        yield from m.transport.finish_route(self, lot)
        lot.completed_time = m.now
        m.completed += 1
        m.logger.emit(m.now, "LOT_COMPLETE", lot, value=m.now - lot.release_time)
        m.logger.lot(lot)
        del m.lots[lot.lot_id]
        if m.draining and not m.lots:
            # Stop at the last completion, after other events at the same timestamp.
            m.env.main().activate(priority=float("inf"))


class CascadeGate(sim.Component):
    def setup(self, model, eq, interval):
        self.model, self.eq, self.interval = model, eq, interval

    def process(self):
        while True:
            yield self.hold(self.interval)
            self.eq.gate_open = True
            self.eq.gate_worker = None
            self.eq.gate_idle = self
            self.model.dispatch(self.eq.group)
            yield self.passivate()


class EquipmentRun(sim.Component):
    def setup(self, model, eq, lots):
        self.model, self.eq = model, eq
        self.assign(lots)

    def assign(self, lots):
        self.lots = lots
        self.transfers = len(lots)
        self.phase = "TRANSFER"
        self.phase_started, self.phase_duration, self.paused_at = self.model.now, 0.0, None

    def start_cascade_gate(self, step, lot):
        """Open the next entry after this lot's wafer/lot entry interval."""
        m, eq = self.model, self.eq
        if eq.group.kind != "cascading":
            return
        gap = step.cascade_interval * (lot.wafers if step.unit.lower() == "wafer" else 1)
        if eq.gate_idle is not None:
            gate, eq.gate_idle = eq.gate_idle, None
            gate.interval = gap
            gate.activate()
            eq.gate_worker = gate
        else:
            eq.gate_worker = CascadeGate(model=m, eq=eq, interval=gap, env=m.env)

    def stage(self, name, duration, on_start=None):
        m, eq = self.model, self.eq
        if (m.config.interruptible_maintenance and m.now in eq.pm_start_times
                and (duration > 0 or on_start is not None)):
            # A preceding phase may finish exactly when a fixed PM becomes due.
            # Let the due event block this new phase before its on_start callback.
            yield self.hold(0, priority=9)
        yield self.wait((eq.up, True))
        self.phase = name
        # Observable phase clock for expected arrivals; paused during outages.
        self.phase_started, self.phase_duration, self.paused_at = m.now, duration, None
        eq.phases[self] = name
        m.refresh_state(eq)
        if on_start is not None:
            on_start()
        if name in {"LOADING", "UNLOADING"}:
            for lot in self.lots:
                m.logger.emit(m.now, "PHASE_START", lot, eq, phase=name)
        yield self.hold(duration)
        if name in {"LOADING", "UNLOADING"}:
            for lot in self.lots:
                m.logger.emit(m.now, "PHASE_END", lot, eq, phase=name)

    def process(self):
        while True:
            yield from self.run_cycle()
            self.lots = []
            self.eq.idle_workers.append(self)
            yield self.passivate()

    def run_cycle(self):
        m, eq, lots = self.model, self.eq, self.lots
        step, group = lots[0].step, eq.group
        if group.kind == "batch":
            Batch(lots)
        m.transport.prepare_processing(lots, eq)
        yield self.wait((eq.up, True))
        params = m.data.setup_parameters(eq, step)
        setup_duration = params[1]
        if step.setup and (eq.current_setup != step.setup or step.setup_when == "always"):
            m.logger.emit(m.now, "SETUP_START", lots[0], eq, value=setup_duration,
                          old=eq.current_setup, new=step.setup)
            yield from self.stage("SETUP", setup_duration)
            eq.current_setup, eq.setup_runs = step.setup, 0
            m.logger.emit(m.now, "SETUP_END", lots[0], eq)
        yield from self.stage("LOADING", group.loading)

        def start_processing():
            for lot in lots:
                m.check_cqt(lot, eq)
                anchor = lot.route.dedication_anchor.get(step.number)
                if anchor is not None:
                    lot.ltl_history[anchor] = eq.eqp_id
                    lot.ltl_history[step.number] = eq.eqp_id
                m.logger.emit(m.now, "STEP_IN", lot, eq)
            eq.reserved = False
            self.start_cascade_gate(step, lots[0])

        wafers = sum(l.wafers for l in lots)
        duration = step.duration_from_raw(step.mean, wafers, group.kind)
        yield from self.stage("PROCESSING", duration, on_start=start_processing)
        for lot in lots:
            m.processing_end(lot, eq)
        eq.cum_wafers += wafers
        eq.setup_runs += len(lots)
        m.check_counter_pm(eq)
        yield from self.stage("UNLOADING", group.unloading)
        yield from m.transport.finish_processing(self, lots, eq)
        eq.active.remove(self)
        eq.phases.pop(self, None)
        if group.kind != "cascading":
            eq.gate_open = True
        m.refresh_state(eq)
        m.try_pm(eq)
        m.dispatch(group)


class PM(sim.Component):
    def setup(self, model, eq, spec):
        self.model, self.eq, self.spec = model, eq, spec
        self.next_due = sample(model.rng_pm, spec.first_distribution, spec.first) * eq.ordinal / eq.group.count
        self.pending = False

    def process(self):
        while True:
            if self.spec.counter:
                yield self.passivate()
            else:
                yield self.hold(till=self.next_due)
                self.request()
                yield self.passivate()

    def request(self):
        if not self.pending:
            self.pending = True
            self.eq.pending_pm.append(self)
            self.model.logger.emit(self.model.now, "PM_DUE", eq=self.eq, schedule=self.spec.name)
            self.model.try_pm(self.eq)

    def reset(self):
        self.pending = False
        if self in self.eq.pending_pm:
            self.eq.pending_pm.remove(self)
        self.next_due = (self.eq.cum_wafers if self.spec.counter else self.model.now) + self.spec.interval
        if not self.spec.counter:
            self.activate(at=self.next_due)


class PMRun(sim.Component):
    def setup(self, model, eq, schedule):
        self.model, self.eq, self.schedule = model, eq, schedule

    def process(self):
        m, eq, schedule = self.model, self.eq, self.schedule
        eq.down = True
        eq.up.set(False)
        m.set_state(eq, "PM_DOWN")
        m.logger.emit(m.now, "PM_START", eq=eq, schedule=schedule.spec.name)
        duration = schedule.spec.mean
        yield self.hold(duration)
        schedule.reset()
        m.logger.emit(m.now, "PM_END", eq=eq, schedule=schedule.spec.name)
        eq.down, eq.maintenance = False, None
        eq.up.set(True)
        m.refresh_state(eq)
        m.try_pm(eq)
        m.dispatch(eq.group)


class FixedCalendarPM(sim.Component):
    """Execute the same absolute, precomputed PM windows the planner sees."""
    def setup(self, model, eq):
        self.model, self.eq = model, eq

    def process(self):
        m, eq = self.model, self.eq
        for start, end, names in eq.pm_calendar.windows:
            # Let a job ending exactly at the boundary finish (priority 0),
            # but start PM before same-time dispatch decisions (priority 10).
            yield self.hold(till=start, priority=5)
            if eq.active or eq.reserved or eq.down:
                raise RuntimeError(f"Fixed PM overlaps active equipment {eq.eqp_id} at {start}")
            eq.down = True
            eq.up.set(False)
            if m.lookahead is not None:
                m.lookahead.tool_state_changed(eq)
            m.set_state(eq, "PM_DOWN")
            m.logger.emit(m.now, "PM_START", eq=eq, schedule=" + ".join(names), fixed=True)
            yield self.hold(till=end, priority=-20)
            eq.down = False
            eq.up.set(True)
            m.logger.emit(m.now, "PM_END", eq=eq, schedule=" + ".join(names), fixed=True)
            m.refresh_state(eq)
            m.try_pm(eq)
            m.dispatch(eq.group)


class LogFlush(sim.Component):
    def setup(self, model):
        self.model = model

    def process(self):
        next_report = 86400
        while True:
            yield self.hold(self.model.config.flush_interval)
            self.model.logger.flush()
            if self.model.config.progress and self.model.now >= next_report:
                print(f"Day {self.model.now / 86400:.1f}: released={self.model.released}, "
                      f"completed={self.model.completed}, WIP={self.model.released - self.model.completed}",
                      file=sys.stderr, flush=True)
                next_report = self.model.now + 86400
