"""Deterministic dispatch rankings; smaller tuples have higher priority."""
import math


def fifo(model, lot, eq, wafers):
    return lot.queue_time, lot.lot_id


def edd(model, lot, eq, wafers):
    return lot.due_time_sec, lot.queue_time, lot.lot_id


def spt(model, lot, eq, wafers):
    duration = lot.step.duration_from_raw(lot.step.mean, lot.wafers if wafers is None else wafers, eq.group.kind)
    return duration, lot.queue_time, lot.lot_id


def lpt(model, lot, eq, wafers):
    """Longest expected current-step processing time first; FIFO breaks ties."""
    duration = lot.step.duration_from_raw(lot.step.mean, lot.wafers if wafers is None else wafers, eq.group.kind)
    return -duration, lot.queue_time, lot.lot_id


def sptssu(model, lot, eq, wafers):
    duration = lot.step.duration_from_raw(lot.step.mean, lot.wafers if wafers is None else wafers, eq.group.kind)
    return duration + model.data.setup_parameters(eq, lot.step)[1], lot.queue_time, lot.lot_id


def cqt(model, lot, eq, wafers):
    active = lot.active_cqts.get(lot.step.number)
    deadline = active[0] + active[1] if active else math.inf
    return deadline, lot.queue_time, lot.lot_id


def dataset(model, lot, eq, wafers):
    return model.dispatcher.key(lot, eq, model.now)


POLICIES = {"fifo": fifo, "edd": edd, "spt": spt, "lpt": lpt, "sptssu": sptssu, "cqt": cqt, "dataset": dataset}
