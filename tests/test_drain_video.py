import json
import sqlite3
import sys

import pytest
from PIL import Image

from Data.config import SimConfig
from FAB_Model.equipment import ToolGroup
from FAB_Model.route import RouteStep
from Simulation_Engine.sim_env import FabSimulation
from test_simulator import model, release


def test_drain_finishes_last_lot_without_extending_kpi_window(tmp_path):
    data = model([RouteStep(1, "G", mean=10)], releases=[release(count=2)])
    cfg = SimConfig(duration=5, warmup=2, drain=True, drain_limit=100,
                    output_dir=tmp_path, enable_pm=True, enable_breakdown=False)
    result = FabSimulation(cfg, data).run()
    assert result["simulation_end_seconds"] == 20
    assert result["drain_seconds"] == 15
    assert result["drain_completed"] is True
    assert result["total_completed_lots"] == 2
    assert result["remaining_lots_at_end"] == 0
    assert result["observation_end_seconds"] == 5
    assert result["processing_utilization"] == 1
    assert result["completed_lots"] == 0
    assert result["wip_lots"] == 2
    with sqlite3.connect(tmp_path / "simulation.sqlite") as db:
        assert db.execute("SELECT status,duration FROM runs WHERE run_id=?", (result["run_id"],)).fetchone() == ("complete", 20)
        assert db.execute("SELECT COUNT(*) FROM events WHERE run_id=? AND event='LOT_COMPLETE' AND time>5", (result["run_id"],)).fetchone()[0] == 2


def test_drain_reports_batch_that_cannot_reach_minimum(tmp_path):
    data = model([RouteStep(1, "G", unit="Batch", mean=5, batch_min=3, batch_max=5)],
                 [ToolGroup("G", "A", 1, kind="batch")], [release(count=2)])
    cfg = SimConfig(duration=5, warmup=1, drain=True, drain_limit=20,
                    output_dir=tmp_path, enable_pm=True, enable_breakdown=False)
    result = FabSimulation(cfg, data).run()
    assert result["simulation_end_seconds"] == 25
    assert result["run_status"] == "drain_limit_reached"
    assert result["drain_completed"] is False
    assert result["remaining_lots_at_end"] == 2
    assert result["total_completed_lots"] == 0


def test_saved_gif_includes_draining_and_is_reported(tmp_path):
    data = model([RouteStep(1, "G", mean=12)], releases=[release()])
    cfg = SimConfig(duration=5, drain=True, drain_limit=20, animate=True,
                    animation_blind=True, animation_speed=10, video_format="gif",
                    video_fps=5, output_dir=tmp_path, enable_pm=True, enable_breakdown=False)
    result = FabSimulation(cfg, data).run()
    assert result["simulation_end_seconds"] == 12
    folder = tmp_path / result["run_id"]
    with Image.open(folder / "simulation.gif") as gif:
        assert gif.n_frames > 2
        assert gif.size == (1500, 850)
    assert json.loads((folder / "kpi.json").read_text(encoding="utf-8"))["video_file"] == result["video_file"]


@pytest.mark.parametrize("extra,expected_warmup,expected_drain", [
    ([], 4.5 * 86400, False),
    (["--warmup-days", "0"], 0, False),
    (["--drain"], 4.5 * 86400, True),
])
def test_cli_defaults_to_half_warmup_without_drain(monkeypatch, tmp_path, extra, expected_warmup, expected_drain):
    import main

    captured = {}

    class StubSimulation:
        def __init__(self, config):
            captured["config"] = config

        def run(self):
            return {}

    monkeypatch.setattr(main, "FabSimulation", StubSimulation)
    monkeypatch.setattr(sys, "argv", ["main.py", "--days", "9", "--output", str(tmp_path), *extra])
    main.main()
    assert captured["config"].warmup == expected_warmup
    assert captured["config"].drain is expected_drain


@pytest.mark.parametrize("limit", [0, -1, float("nan")])
def test_invalid_drain_limit(limit):
    with pytest.raises(ValueError, match="drain_limit"):
        SimConfig(drain_limit=limit).validate()
