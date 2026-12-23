"""Small shared fixtures for production dispatch tests."""
from FAB_Model.lot import Lot
from FAB_Model.route import Route, RouteStep


def lot(name, group="B", *, product="P", wafers=25, kind="table", min_wafers=1, max_wafers=150, duration=10):
    step = RouteStep(1, group, unit="Batch" if kind == "batch" else "Lot", mean=duration,
                     batch_min=min_wafers, batch_max=max_wafers)
    return Lot(name, product, Route("R", [step]), wafers, 1, False, 0, 100)
