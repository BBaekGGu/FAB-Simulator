"""Serialized corrective maintenance and fixed-calendar PM.

Each due request is retained, including PMs due while a repair is running.
Calendar due dates remain anchored to the original calendar. A task does not
release a suspended job until all requests already due have been serviced.
"""
from collections import deque

import salabim as sim

from FAB_Model.route import sample


class MaintenanceController(sim.Component):
    def setup(self, model, eq):
        self.model, self.eq = model, eq
        self.pending = deque()
        self.suspended = []
        self.current = None  # (distribution, mean, start); never the sampled repair time

    def request(self, kind, duration, name, source=None):
        m, eq = self.model, self.eq
        event = "BREAKDOWN_DUE" if kind == "failure" else "PM_DUE"
        if kind != "counter_pm":  # counter schedule already emitted PM_DUE
            m.logger.emit(m.now, event, eq=eq, schedule=name, fixed=(kind == "calendar_pm"))
        self.pending.append((kind, duration, name, source, m.now))
        if not eq.down:
            # Block dispatch synchronously and suspend the remaining phase once.
            eq.down = True
            eq.up.set(False)
            for job in eq.active:
                if job.phase in {"SETUP", "LOADING", "PROCESSING", "UNLOADING"} and job.isscheduled():
                    job.interrupt()
                    job.paused_at = m.now
                    self.suspended.append(job)
            gate = getattr(eq, "gate_worker", None)
            if gate and gate.isscheduled():
                gate.interrupt()
                self.suspended.append(gate)
        if m.lookahead is not None:
            m.lookahead.tool_state_changed(eq)
        if self.ispassive():
            # Calendar PM and failure due at the same instant are enqueued first.
            self.activate(priority=8)

    def process(self):
        m, eq = self.model, self.eq
        yield self.passivate()
        while True:
            while self.pending:
                kind, duration, name, source, due = self.pending.popleft()
                is_failure = kind == "failure"
                if is_failure:
                    duration = sample(source.rng, source.spec.distribution, source.spec.mean)
                self.current = ((source.spec.distribution, source.spec.mean, m.now) if is_failure
                                else ("constant", duration, m.now))
                m.set_state(eq, "BREAKDOWN" if is_failure else "PM_DOWN")
                m.logger.emit(m.now, "BREAKDOWN_START" if is_failure else "PM_START",
                              eq=eq, schedule=name, due_time=due, fixed=(kind == "calendar_pm"))
                yield self.hold(duration, priority=8)
                self.current = None
                m.logger.emit(m.now, "BREAKDOWN_END" if is_failure else "PM_END",
                              eq=eq, schedule=name, due_time=due, fixed=(kind == "calendar_pm"))
                if is_failure:
                    source.activate(priority=8)
                elif kind == "counter_pm":
                    source.reset()
            eq.down = False
            eq.up.set(True)
            m.refresh_state(eq)
            for job in self.suspended:
                if getattr(job, "paused_at", None) is not None:
                    job.phase_started += m.now - job.paused_at
                    job.paused_at = None
                job.resume()
            self.suspended.clear()
            if m.lookahead is not None:
                m.lookahead.tool_state_changed(eq)
            m.try_pm(eq)
            m.dispatch(eq.group)
            if self.pending:
                continue
            yield self.passivate()


class InterruptibleCalendarPM(sim.Component):
    def setup(self, model, eq):
        self.model, self.eq = model, eq

    def process(self):
        for start, end, names in self.eq.pm_calendar.windows:
            # Work ending at the boundary finishes before the PM becomes due.
            yield self.hold(till=start, priority=5)
            self.eq.maintenance_manager.request("calendar_pm", end - start, " + ".join(names))


class FailureClock(sim.Component):
    def setup(self, model, eq, spec):
        self.model, self.eq, self.spec = model, eq, spec
        # Common random numbers: one stream per (equipment, failure schedule), so
        # failure and repair draws do not depend on the dispatching policy.
        self.rng = model.substream("down", eq.eqp_id, spec.name)

    def process(self):
        eq, spec = self.eq, self.spec
        yield self.hold(sample(self.rng, spec.first_distribution, spec.first), priority=6)
        while True:
            eq.maintenance_manager.request("failure", None, spec.name, source=self)
            # Restart the clock only after this failure's repair has completed.
            yield self.passivate()
            yield self.hold(sample(self.rng, spec.interval_distribution, spec.interval), priority=6)
