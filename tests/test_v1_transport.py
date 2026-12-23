"""V1 transport is sampled before tool selection."""
import random
import csv
import json

import pytest

from Data.config import SimConfig
from FAB_Model.equipment import ToolGroup, Equipment
from FAB_Model.route import Route, RouteStep
from Transport.v1 import DistributionTransport
from Simulation_Engine.sim_env import FabSimulation
from test_simulator import model, release, run, times
from test_maintenance import failure


def test_v1_delivers_to_common_queue_without_reserving_the_machine(tmp_path):
    groups = [ToolGroup("A", "A", 1), ToolGroup("B", "A", 1)]
    data = model([RouteStep(1, "A", mean=2, cqt_target=2, cqt_limit=4),
                  RouteStep(2, "B", mean=2)], groups,
                 [release(product="P"), release(product="Q", route="R2", start=5)])
    data.routes["R2"] = Route("R2", [RouteStep(1, "B", mean=2)])
    data.transport = {("Fab", "Fab"): ("constant", 5, 0)}
    _, events, _, _ = run(tmp_path, data, duration=30, model_version="v1", enable_pm=True)
    assert [(e["time"], e["eqp_id"]) for e in events if e["event"] == "STEP_IN"] == [
        (0, "A_001"), (5, "B_001"), (7, "B_001")]
    assert times(events, "TRANSFER_START") == [2]
    assert times(events, "TRANSFER_END") == [7]
    assert [(e["time"], e["value"]) for e in events if e["event"] == "CQT_CHECK"] == [(7, 5)]


def test_v1_failure_can_outlast_the_transfer(tmp_path):
    groups = [ToolGroup("A", "A", 1), ToolGroup("B", "A", 1)]
    data = model([RouteStep(1, "A", mean=2), RouteStep(2, "B", mean=2)], groups, [release()])
    data.transport = {("Fab", "Fab"): ("constant", 5, 0)}
    data.breakdown = [failure("B", 3, 8)]
    _, events, _, _ = run(tmp_path, data, duration=30, model_version="v1", enable_pm=True, enable_breakdown=True)
    assert times(events, "TRANSFER_END") == [7]
    assert times(events, "STEP_IN") == [0, 11]
    assert times(events, "PROCESS_END") == [2, 13]


def test_v1_dataset_uniform_sampling_uses_seconds_and_is_seeded():
    group = ToolGroup("G", "A", 1)
    data = model([RouteStep(1, "G")], [group], [release()])
    data.transport = {("Fab", "Fab"): ("uniform", 450, 150)}
    equipment = Equipment("G_001", group, 1, 0, 0, 1)
    strategy = DistributionTransport(SimConfig(model_version="v1"), data, random.Random(42))
    values = [strategy.time_to_group(equipment, group) for _ in range(100)]
    assert all(300 <= x <= 600 for x in values)
    strategy2 = DistributionTransport(SimConfig(model_version="v1"), data, random.Random(42))
    assert values == [strategy2.time_to_group(equipment, group) for _ in range(100)]
    assert strategy.time_to_group(None, group) == 0


def test_version_defaults_and_invalid_combination():
    v1 = SimConfig(model_version="v1", enable_breakdown=False)
    v1.validate()
    assert not v1.interruptible_maintenance
    v1_with_failure = SimConfig(model_version="v1")
    v1_with_failure.validate()
    assert v1_with_failure.interruptible_maintenance
    with pytest.raises(ValueError, match="Only V1"):
        SimConfig(model_version="v2").validate()
    with pytest.raises(ValueError):
        SimConfig(model_version="invalid").validate()


def test_v1_warmup_diagnostics_reports_sampled_transport(tmp_path):
    data = model([RouteStep(1, "A", mean=2), RouteStep(2, "B", mean=2)],
                 [ToolGroup("A", "A", 1), ToolGroup("B", "A", 1)], [release()])
    data.transport = {("Fab", "Fab"): ("constant", 5, 0)}
    cfg = SimConfig(model_version="v1", enable_breakdown=False, warmup_diagnostics=True,
                    duration=30, output_dir=tmp_path, run_output_dir=tmp_path / "run")
    result = FabSimulation(cfg, data).run()
    folder = tmp_path / "run"
    with (folder / "daily.csv").open(encoding="utf-8-sig", newline="") as stream:
        row = list(csv.DictReader(stream))[0]
    info = json.loads((folder / "run_info.json").read_text(encoding="utf-8"))
    assert result["completed_lots"] == 1
    assert row["transfers_completed"] == "1"
    assert float(row["completed_transfer_mean_seconds"]) == 5
    assert info["model_version"] == "v1"
    assert "setup_equipment_seconds" in row
