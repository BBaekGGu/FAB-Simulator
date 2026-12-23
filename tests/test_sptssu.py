import json
import sqlite3

import pytest

from Data.config import SimConfig
from Data.data_loader import ModelData
from FAB_Model.equipment import ToolGroup
from FAB_Model.route import Route, RouteStep
from Simulation_Engine.sim_env import FabSimulation
from test_simulator import release
from helpers import lot as pilot_lot


def _step(mean, setup, setup_time=10, **kwargs):
    return RouteStep(1, "A", mean=mean, setup=setup, setup_when="need", setup_time=setup_time, **kwargs)








def test_maintenance_immediate_sptssu_compares_each_machines_setup(tmp_path):
    group = ToolGroup("A", "A", 2)
    data = ModelData({"A": group}, {"R": Route("R", [_step(1, "B")])}, [release()],
                     transport={("Fab", "Fab"): ("constant", 0, 0)})
    cfg = SimConfig(duration=3, policy="sptssu", output_dir=tmp_path)
    fab = FabSimulation(cfg, data)
    fab.equipment["A_001"].current_setup = "A"
    fab.equipment["A_002"].current_setup = "B"
    result = fab.run()
    assert result["total_completed_lots"] == 1
    with sqlite3.connect(tmp_path / "simulation.sqlite") as db:
        selected = db.execute("SELECT eqp_id FROM events WHERE event='ASSIGNED'").fetchone()[0]
    assert selected == "A_002"




def test_sptssu_always_setup_is_counted_even_if_recipe_matches(tmp_path):
    group = ToolGroup("A", "A", 1)
    data = ModelData({"A": group}, {"R": Route("R", [RouteStep(1, "A", mean=3, setup="A", setup_when="always", setup_time=7)])},
                     [release()], transport={("Fab", "Fab"): ("constant", 0, 0)})
    cfg = SimConfig(duration=2, policy="sptssu", output_dir=tmp_path, warmup_diagnostics=True)
    fab = FabSimulation(cfg, data)
    eq = fab.equipment["A_001"]
    eq.current_setup = "A"
    item = pilot_lot("x", group="A")
    item.route = data.routes["R"]
    assert fab.dispatch_selector.rank(item, eq)[0] == pytest.approx(10)


def test_v1_batch_sptssu_compares_whole_batch_duration(tmp_path):
    group = ToolGroup("A", "A", 1, kind="batch")
    data = ModelData({"A": group}, {"R": Route("R", [RouteStep(1, "A", mean=1)])},
                     [release(count=0)], transport={("Fab", "Fab"): ("constant", 0, 0)})
    cfg = SimConfig(duration=5, policy="sptssu", warmup_diagnostics=True, output_dir=tmp_path)
    fab = FabSimulation(cfg, data)
    for product, size, count, unit, mean in (("A", 1, 4, "Wafer", 1), ("B", 2, 2, "Batch", 3)):
        route = Route(product, [RouteStep(1, "A", unit=unit, mean=mean, batch_min=4, batch_max=4)])
        for i in range(count):
            item = pilot_lot(f"{product}{i}", group="A", product=product, wafers=size,
                             kind="batch", min_wafers=4, max_wafers=4)
            item.route = route
            group.queue.append(item)
    decision = fab.dispatch_selector.choose_immediate(group)
    assert decision["lot_ids"] == ["B0", "B1"]
