import csv
import json
import sqlite3
from pathlib import Path

import pytest
from Data.config import SimConfig
from Analysis.db_manager import DBManager
from Analysis.kpi_analyzer import KPIAnalyzer
from FAB_Model.equipment import ToolGroup
from FAB_Model.route import RouteStep
from Simulation_Engine.sim_env import FabSimulation
from test_simulator import model, release


def read_events(path, run_id):
    with sqlite3.connect(path / "simulation.sqlite") as db:
        return [(t, e, lot, eq, json.loads(detail)) for t, e, lot, eq, detail in db.execute(
            "SELECT time,event,lot_id,eqp_id,detail FROM events WHERE run_id=? ORDER BY id", (run_id,))]


def test_cqt_pending_is_snapshotted_at_observation_end_before_drain(tmp_path):
    data = model([RouteStep(1, "A", mean=1, cqt_target=2, cqt_limit=2), RouteStep(2, "B", mean=1)],
                 [ToolGroup("A", "A", 1), ToolGroup("B", "B", 1, loading=10)], [release()])
    cfg = SimConfig(duration=5, warmup=1, drain=True, drain_limit=100,
                    output_dir=tmp_path, enable_pm=True, enable_breakdown=False)
    result = FabSimulation(cfg, data).run()
    assert result["drain_completed"] is True
    assert result["cqt_checks"] == 0
    assert result["cqt_pending_at_observation_end"] == 1
    assert result["cqt_pending_overdue_at_observation_end"] == 1
    with (Path(result["output_directory"]) / "cqt_pending_at_observation_end.csv").open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 1 and float(rows[0]["elapsed_seconds"]) == pytest.approx(4)


def test_cqt_check_at_horizon_is_pending_for_half_open_window(tmp_path):
    data = model([RouteStep(1, "A", mean=1, cqt_target=2, cqt_limit=2), RouteStep(2, "B", mean=1)],
                 [ToolGroup("A", "A", 1), ToolGroup("B", "B", 1, loading=4)], [release()])
    cfg = SimConfig(duration=5, output_dir=tmp_path, enable_pm=True, enable_breakdown=False)
    result = FabSimulation(cfg, data).run()
    assert result["cqt_checks"] == 0
    assert result["cqt_pending_at_observation_end"] == 1
    assert result["cqt_pending_overdue_at_observation_end"] == 1


