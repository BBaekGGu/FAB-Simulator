"""V1 material transport using the dataset's tool-group travel distribution."""
from FAB_Model.route import sample


class DistributionTransport:
    def __init__(self, config, data, rng):
        self.config, self.data, self.rng = config, data, rng
        self.in_transit = {}  # lot_id: (lot, destination tool group, start); no sampled arrival

    def bind(self, fab):
        self.fab = fab

    def has_ready(self, group):
        return False

    def dispatch(self, group):
        self.fab.dispatch_v1(group)

    def time_to_group(self, origin, group, rng=None):
        if origin is None:
            return 0.0
        key = (origin.group.location, group.location)
        if key not in self.data.transport:
            raise ValueError(f"Missing transport distribution: {key}")
        return sample(rng or self.rng, *self.data.transport[key])

    def on_release(self, lot):
        pass

    def to_group(self, component, lot, group):
        if lot.location is not None:
            m = component.model
            start = m.now
            m.logger.emit(start, "TRANSFER_START", lot, origin=lot.location.eqp_id,
                          destination_toolgroup=group.name)
            self.in_transit[lot.lot_id] = (lot, group.name, start)
            yield component.hold(self.time_to_group(lot.location, group, lot.rng_transport))
            del self.in_transit[lot.lot_id]
            m.logger.emit(m.now, "TRANSFER_END", lot, value=m.now-start,
                          destination_toolgroup=group.name)

    def finish_route(self, component, lot):
        if False:
            yield

    def prepare_processing(self, lots, eq):
        for lot in lots:
            lot.location = eq

    def finish_processing(self, job, lots, eq):
        for lot in lots:
            job.model.logger.emit(job.model.now, "STEP_OUT", lot, eq)
            lot.component.activate()
        if False:
            yield
