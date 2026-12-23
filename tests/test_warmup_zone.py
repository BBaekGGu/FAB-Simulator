import random
import pytest
from Data.config import SimConfig
from Data.data_loader import ModelData
from Data.layout_generator import generate_layout
from FAB_Model.equipment import Equipment, ToolGroup
from FAB_Model.route import RouteStep
from Analysis.db_manager import DBManager
from Analysis.kpi_analyzer import KPIAnalyzer
from Simulation_Engine.sim_env import FabSimulation
from test_simulator import model, release


def eq(name, x, y):
    return Equipment(name, ToolGroup("G", "A", 1), 1, x, y, 1)






def test_warmup_window_clips_lots_states_events_and_keeps_preexisting_wip(tmp_path):
    cfg = SimConfig(duration=30, warmup=10, output_dir=tmp_path)
    db = DBManager(tmp_path / "results.sqlite", cfg)
    run = db.run_id
    db.connection.execute("INSERT INTO equipment VALUES (?,?,?,?,?,?)",
                          (run, "e", "g", 0, 0, 1))
    lots = [(run, "a", "P", 25, 1, 0, 100, 15),
            (run, "b", "P", 25, 1, 5, 100, 25),
            (run, "c", "Q", 25, 1, 10, 100, 20),
            (run, "d", "Q", 25, 1, 20, 100, None)]
    states = [(run, "e", "g", "IDLE", 0, 5),
              (run, "e", "g", "PROCESSING", 5, 15),
              (run, "e", "g", "PM_DOWN", 15, 25),
              (run, "e", "g", "IDLE", 25, 30)]
    events = [(run, 9, "CQT_CHECK", "a", "e", 1, 9, "{}"),
              (run, 10, "CQT_CHECK", "a", "e", 1, 10, "{}"),
              (run, 10, "CQT_VIOLATION", "a", "e", 1, 1, "{}"),
              (run, 30, "CQT_CHECK", "a", "e", 1, 30, "{}")]
    db.write(events, states, lots)
    db.finish()
    kpi, intervals, products = KPIAnalyzer(db, cfg).analyze()
    db.close()
    assert kpi["observation_seconds"] == 20
    assert (kpi["initial_wip_lots"], kpi["released_lots"],
            kpi["completed_lots"], kpi["wip_lots"]) == (2, 2, 3, 1)
    assert kpi["average_wip_lots"] == pytest.approx(2)
    assert kpi["processing_utilization"] == pytest.approx(.25)
    assert kpi["mean_tat_seconds"] == pytest.approx(15)
    assert kpi["cqt_checks"] == kpi["cqt_violations"] == 1
    assert dict(zip(intervals.state, intervals.seconds)) == {"IDLE": 5, "PROCESSING": 5, "PM_DOWN": 10}
    assert products.loc["P", "completed_lots"] == 2
    assert products.loc["P", "released_lots"] == 0
    assert products.loc["Q", "released_lots"] == 2


def test_release_continues_across_warmup_and_logs_preserved(tmp_path):
    spec = release()
    spec.interval = 5
    cfg = SimConfig(duration=24, warmup=10, output_dir=tmp_path,
                    enable_pm=True, enable_breakdown=False)
    result = FabSimulation(cfg, model([RouteStep(1, "G", mean=1)], releases=[spec])).run()
    assert result["released_lots"] == 3
    assert result["completed_lots"] == 3
    assert result["wip_lots"] == 0
    assert result["events"]["LOT_RELEASE"] == 3
    import sqlite3
    with sqlite3.connect(tmp_path / "simulation.sqlite") as db:
        times = [x[0] for x in db.execute("SELECT time FROM events WHERE event=\'LOT_RELEASE\' ORDER BY time")]
    assert times == [0, 5, 10, 15, 20]


def test_invalid_warmup_and_grid():
    for warmup in (-1, 10, 11, float("nan")):
        with pytest.raises(ValueError):
            SimConfig(duration=10, warmup=warmup).validate()
    with pytest.raises(TypeError):
        SimConfig(zone_grid=25)



def test_cqt_timer_started_before_warmup_is_checked_after_warmup(tmp_path):
    groups = [ToolGroup("A", "A", 1), ToolGroup("B", "B", 1)]
    steps = [RouteStep(1, "A", mean=5, cqt_target=2, cqt_limit=10),
             RouteStep(2, "B", mean=5)]
    cfg = SimConfig(duration=30, warmup=10,
                    output_dir=tmp_path, enable_pm=True, enable_breakdown=False)
    data = model(steps, groups, [release()])
    data.transport[("Fab", "Fab")] = ("constant", 12.5, 0)
    result = FabSimulation(cfg, data).run()
    assert result["initial_wip_lots"] == 1
    assert result["released_lots"] == 0
    assert result["completed_lots"] == 1
    assert result["mean_tat_seconds"] == pytest.approx(22.5)
    assert result["cqt_checks"] == result["cqt_violations"] == 1
    import sqlite3
    with sqlite3.connect(tmp_path / "simulation.sqlite") as db:
        starts = db.execute("SELECT time FROM events WHERE event=\'CQT_START\'").fetchall()
        checks = db.execute("SELECT time,value FROM events WHERE event=\'CQT_CHECK\'").fetchall()
    assert starts == [(5,)]
    assert checks == [(17.5, 12.5)]
