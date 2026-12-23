import json


class SimEventLogger:
    def __init__(self, db, capacity=5000):
        self.db, self.capacity = db, capacity
        self.events, self.states, self.lots = [], [], []
        self.observer = None

    def emit(self, time, event, lot=None, eq=None, value=None, **detail):
        if self.observer is not None:
            self.observer.on_event(time, event, lot, eq, value, detail)
        self.events.append((self.db.run_id, time, event,
            lot.lot_id if lot else None, eq.eqp_id if eq else None,
            lot.step.number if lot and lot.index < len(lot.route.steps) else None,
            value, json.dumps(detail, ensure_ascii=False)))
        self.check_flush()

    def lot(self, lot):
        self.lots.append((self.db.run_id, lot.lot_id, lot.product, lot.wafers,
            lot.priority, lot.release_time, lot.due_time_sec, lot.completed_time))
        self.check_flush()

    def state_interval(self, eq, end):
        if end > eq.state_since:
            self.states.append((self.db.run_id, eq.eqp_id, eq.group.name,
                                eq.state, eq.state_since, end))
        eq.state_since = end
        self.check_flush()

    def check_flush(self):
        if len(self.events) + len(self.states) + len(self.lots) >= self.capacity:
            self.flush()

    def flush(self):
        self.db.write(self.events, self.states, self.lots)
        self.events.clear()
        self.states.clear()
        self.lots.clear()
