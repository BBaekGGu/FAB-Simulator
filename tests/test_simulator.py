from datetime import datetime, timedelta
import json
import random
import sqlite3
import pytest

from Data.config import SimConfig
from Data.data_loader import DataLoader, ModelData, ReleaseSpec, MaintenanceSpec, seconds
from Data.layout_generator import generate_layout
from FAB_Model.equipment import ToolGroup, Equipment
from FAB_Model.route import Route, RouteStep
from FAB_Model.lot import Lot
from FAB_Model.dispatcher import Dispatcher
from Transport.v1 import DistributionTransport
from Simulation_Engine.sim_env import FabSimulation

EPOCH = datetime(2020, 1, 1)


def release(count=1, wafers=1, start=0, product="P", route="R", priority=10, hot=False):
    return ReleaseSpec(product, route, "regular", priority, hot, wafers,
                       EPOCH + timedelta(seconds=start), EPOCH + timedelta(days=1), count=count)


def model(steps, groups=None, releases=None):
    groups = groups or [ToolGroup("G", "A", 1)]
    return ModelData({g.name: g for g in groups}, {"R": Route("R", steps)}, releases or [release()],
                     transport={("Fab", "Fab"): ("constant", 0, 0)})


def run(tmp_path, data, duration=100, **kwargs):
    options = dict(duration=duration, output_dir=tmp_path, enable_pm=True, enable_breakdown=False)
    options.update(kwargs)
    # The current engine always enables PM; fixtures without PM specs remain maintenance-free.
    options["enable_pm"] = True
    config = SimConfig(**options)
    sim = FabSimulation(config, data)
    result = sim.run()
    db = sqlite3.connect(tmp_path / "simulation.sqlite")
    db.row_factory = sqlite3.Row
    events = [dict(r) for r in db.execute("SELECT * FROM events WHERE run_id=? ORDER BY id", (result["run_id"],))]
    states = [dict(r) for r in db.execute("SELECT * FROM equipment_states WHERE run_id=?", (result["run_id"],))]
    db.close()
    return result, events, states, sim


def times(events, name):
    return [e["time"] for e in events if e["event"] == name]


def test_table_wafer_loading_unloading(tmp_path):
    d = model([RouteStep(1, "G", unit="Wafer", mean=5)],
              [ToolGroup("G", "A", 1, loading=2, unloading=3)], [release(wafers=4)])
    result, events, states, _ = run(tmp_path, d)
    assert times(events, "STEP_IN") == [2]
    assert times(events, "PROCESS_END") == [22]
    assert times(events, "LOT_COMPLETE") == [25]
    assert result["mean_tat_seconds"] == 25
    assert sum(s["end"] - s["start"] for s in states) == 100
    assert result["processing_utilization"] == .2


def test_cascade_overlaps_without_double_counting(tmp_path):
    d = model([RouteStep(1, "G", unit="Wafer", mean=10, cascade_interval=2)],
              [ToolGroup("G", "A", 1, kind="cascading")], [release(count=2, wafers=3)])
    result, events, states, _ = run(tmp_path, d)
    assert times(events, "STEP_IN") == [0, 6]
    assert times(events, "PROCESS_END") == [14, 20]
    assert result["processing_utilization"] == .2


def test_batch_min_max_same_product(tmp_path):
    d = model([RouteStep(1, "G", unit="Batch", mean=10, batch_min=4, batch_max=6)],
              [ToolGroup("G", "A", 1, kind="batch")], [release(count=4, wafers=2), release(product="Q", wafers=2)])
    result, events, _, sim = run(tmp_path, d)
    assert times(events, "STEP_IN") == [0, 0, 0]
    assert result["completed_lots"] == 3
    assert result["wip_lots"] == 2
    assert sim.equipment["G_001"].cum_wafers == 6


def test_sampling_zero_skips_transport_and_processing(tmp_path):
    d = model([RouteStep(1, "G", mean=100, sampling_probability=0), RouteStep(2, "G", mean=2)])
    _, events, _, _ = run(tmp_path, d)
    assert times(events, "LOT_COMPLETE") == [2]
    assert not times(events, "TRANSFER_START")
    assert times(events, "STEP_SKIP") == [0]


def test_cqt_includes_unload_load_and_setup(tmp_path):
    d = model([RouteStep(1, "G", mean=5, cqt_target=2, cqt_limit=6),
               RouteStep(2, "G", mean=5, setup="S", setup_when="always", setup_time=4)],
              [ToolGroup("G", "A", 1, loading=2, unloading=3)])
    result, events, _, _ = run(tmp_path, d)
    assert times(events, "CQT_START") == [7]
    check = [e for e in events if e["event"] == "CQT_CHECK"][0]
    assert check["time"] == 16 and check["value"] == 9
    assert result["cqt_violation_rate"] == 1


def test_setup_need_vs_always(tmp_path):
    d = model([RouteStep(1, "G", mean=1, setup="S", setup_when="need", setup_time=3),
               RouteStep(2, "G", mean=1, setup="S", setup_when="need", setup_time=3),
               RouteStep(3, "G", mean=1, setup="S", setup_when="always", setup_time=3)])
    _, events, _, _ = run(tmp_path, d)
    assert times(events, "LOT_COMPLETE") == [9]
    assert len(times(events, "SETUP_START")) == 2


def test_setup_lookup_and_dedication(tmp_path):
    d = model([RouteStep(1, "G", mean=2, setup="S", setup_when="need"),
               RouteStep(2, "G", mean=2, ltl_step=1)], [ToolGroup("G", "A", 2)], [release(count=2)])
    d.setups[(None, "S")] = 3
    _, events, _, _ = run(tmp_path, d)
    for lot_id in {e["lot_id"] for e in events if e["event"] == "LOT_RELEASE"}:
        eqs = [e["eqp_id"] for e in events if e["lot_id"] == lot_id and e["event"] == "STEP_IN"]
        assert len(set(eqs)) == 1


def test_virtual_delay_has_unlimited_capacity_and_no_transfer(tmp_path):
    d = model([RouteStep(1, "D", mean=8)], [ToolGroup("D", "Delay", 1, location="Delay")], [release(count=8)])
    result, events, _, _ = run(tmp_path, d)
    assert times(events, "LOT_COMPLETE") == [8] * 8
    assert not times(events, "TRANSFER_START")
    assert result["physical_equipment"] == 0


def pm(name="G_WK", first=5, interval=1000, counter=False, repair=3):
    return MaintenanceSpec(name, "toolgroup", "G", counter, interval, first, "constant", repair)








def test_breakdown_pauses_and_resumes_remaining_processing(tmp_path):
    d = model([RouteStep(1, "G", mean=10)])
    d.breakdown = [pm("failure", first=4, repair=3)]
    result, events, _, _ = run(tmp_path, d, enable_breakdown=True)
    assert times(events, "LOT_COMPLETE") == [13]
    assert result["processing_utilization"] == .1


def test_horizon_clips_running_processing(tmp_path):
    d = model([RouteStep(1, "G", mean=1000)])
    result, events, states, _ = run(tmp_path, d, duration=15)
    assert result["completed_lots"] == 0
    assert result["mean_tat_seconds"] is None
    assert result["processing_utilization"] == 1
    assert sum(s["end"] - s["start"] for s in states) == 15


def test_dataset_priority_places_hot_lots_first():
    g = ToolGroup("G", "A", 2, wake_rule="wake up Least Setuptime")
    e1, e2 = Equipment("E1", g, 1, 0, 0, 1), Equipment("E2", g, 2, 0, 0, 1)
    e2.current_setup = "S"
    g.equipment = [e1, e2]
    route = Route("R", [RouteStep(1, "G", setup="S", setup_when="need", setup_time=10)])
    low = Lot("1", "P", route, 1, 10, False, 0, 100)
    high = Lot("2", "P", route, 1, 20, False, 0, 100)
    hot = Lot("3", "P", route, 1, 1, True, 0, 100)
    g.queue = [low, high, hot]
    dispatcher = Dispatcher(ModelData({"G": g}, {"R": route}, []))
    assert min(g.queue, key=lambda lot: dispatcher.key(lot, e2, 0)) is hot


def test_forward_ltl_chain_is_dedicated(tmp_path):
    d = model([RouteStep(1, "G", mean=2, ltl_step=2),
               RouteStep(2, "G", mean=2, ltl_step=3), RouteStep(3, "G", mean=2)],
              [ToolGroup("G", "A", 2)], [release(count=3)])
    _, events, _, _ = run(tmp_path, d)
    assert d.routes["R"].dedication_anchor == {1: 1, 2: 1, 3: 1}
    for lot_id in {e["lot_id"] for e in events if e["event"] == "LOT_RELEASE"}:
        eqs = [e["eqp_id"] for e in events if e["lot_id"] == lot_id and e["event"] == "STEP_IN"]
        assert len(eqs) == 3 and len(set(eqs)) == 1


def test_heterogeneous_batch_finds_feasible_subset(tmp_path):
    d = model([RouteStep(1, "G", unit="Batch", mean=2, batch_min=10, batch_max=10)],
              [ToolGroup("G", "A", 1, kind="batch")],
              [release(wafers=6), release(count=2, wafers=5)])
    result, events, _, _ = run(tmp_path, d)
    assert result["completed_lots"] == 2
    assert times(events, "LOT_COMPLETE") == [2, 2]


def test_cascading_failure_freezes_entry_gate(tmp_path):
    d = model([RouteStep(1, "G", unit="Wafer", mean=10, cascade_interval=2)],
              [ToolGroup("G", "A", 1, kind="cascading")], [release(count=2, wafers=3)])
    d.breakdown = [pm("failure", first=4, repair=3)]
    result, events, _, _ = run(tmp_path, d, enable_breakdown=True)
    assert times(events, "STEP_IN") == [0, 9]
    assert times(events, "PROCESS_END") == [17, 23]
    assert result["processing_utilization"] == .2


def test_release_dates_and_due_offsets(tmp_path):
    d = model([RouteStep(1, "G", mean=1)], releases=[release(start=0), release(start=10)])
    _, events, _, _ = run(tmp_path, d)
    assert times(events, "LOT_RELEASE") == [0, 10]
    assert times(events, "LOT_COMPLETE") == [1, 11]


def test_seed_reproducibility(tmp_path):
    def data():
        return model([RouteStep(1, "G", distribution="uniform", mean=10, offset=4)], releases=[release(count=3)])
    a, events_a, _, _ = run(tmp_path / "a", data())
    b, events_b, _, _ = run(tmp_path / "b", data())
    assert a["mean_tat_seconds"] == b["mean_tat_seconds"]
    assert times(events_a, "PROCESS_END") == times(events_b, "PROCESS_END")


@pytest.fixture(scope="module")
def real_data():
    return DataLoader(SimConfig().excel_path).load()


def test_real_lvhm_schema_and_duplicate_offsets(real_data):
    assert len(real_data.routes) == 10
    assert sum(g.count for g in real_data.groups.values() if not g.virtual) == 913
    assert len(real_data.groups) == 106
    assert len(real_data.releases) == 21
    s = real_data.routes["Route_Product_3"].steps[0]
    assert s.offset == pytest.approx(25.0665 * 60)
    assert s.setup_offset == 0
    assert real_data.setup_min_runs["SU128_1"] == 7


def test_layout_dynamic_ports_and_zones(real_data):
    layout, bays, inter = generate_layout(real_data.groups, SimConfig())
    assert len(layout) == 913 and len(bays) == 40 and len(inter) == 3
    assert layout.EQP_ID.is_unique
    assert "Delay_32" not in set(layout.TOOLGROUP)
    assert all(len(p) == 4 for p in layout.PORTS)
    assert (layout.POS_X + layout.WIDTH < 500).all()
    assert (layout.POS_Y + layout.HEIGHT < 240).all()


def test_time_units_fail_on_unknown():
    assert seconds(1, "day") == 86400
    with pytest.raises(ValueError):
        seconds(1, "weeks")
