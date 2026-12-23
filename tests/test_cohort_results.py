import csv
import json
from pathlib import Path

import pytest

from Analysis.experiment_output import make_row
from Data.config import SimConfig
from FAB_Model.equipment import ToolGroup
from FAB_Model.route import RouteStep
from Simulation_Engine.sim_env import FabSimulation
from test_simulator import model, release


def sample_data():
    return model([RouteStep(1, "A", mean=1, cqt_target=2, cqt_limit=2), RouteStep(2, "B", mean=1)],
                 [ToolGroup("A", "A", 1), ToolGroup("B", "B", 1, loading=10)], [release()])


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def test_full_cohort_includes_drain_without_changing_window(tmp_path):
    cfg = SimConfig(duration=5, warmup=1, drain=True, drain_limit=100,
                    output_dir=tmp_path, enable_pm=True, enable_breakdown=False)
    result = FabSimulation(cfg, sample_data()).run()
    assert result["observation_end_seconds"] == 5
    assert result["completed_lots"] == 0 and result["mean_tat_seconds"] is None
    assert result["cqt_checks"] == 0 and result["cqt_pending_at_observation_end"] == 1
    cohort = result["full_cohort"]
    assert cohort["all_lots_completed"] and cohort["mean_tat_seconds"] == pytest.approx(12)
    assert cohort["makespan_seconds"] == pytest.approx(12)
    assert cohort["cqt_checks_observed"] == 1 and cohort["cqt_violations_observed"] == 1
    assert cohort["cqt_excess_seconds_observed"] == pytest.approx(8)
    assert cohort["cqt_pending_at_simulation_end"] == 0
    folder = Path(result["output_directory"])
    assert float(read_csv(folder / "cohort_lots.csv")[0]["tat_seconds"]) == 12
    cqt = read_csv(folder / "cohort_cqt_checks.csv")[0]
    assert float(cqt["elapsed_seconds"]) == 10 and float(cqt["limit_seconds"]) == 2
    assert json.loads((folder / "kpi.json").read_text(encoding="utf-8"))["full_cohort"] == cohort
    assert make_row("fifo", 1, result, 1)["cohort_mean_tat_seconds"] == 12


def test_incomplete_cohort_is_not_mislabeled_as_final(tmp_path):
    cfg = SimConfig(duration=5, warmup=1, drain=False, output_dir=tmp_path,
                    enable_pm=True, enable_breakdown=False)
    result = FabSimulation(cfg, sample_data()).run()
    cohort = result["full_cohort"]
    assert not cohort["all_lots_completed"] and cohort["unfinished_lots"] == 1
    assert cohort["mean_tat_seconds"] is None and cohort["cqt_pending_at_simulation_end"] == 1
    row = make_row("fifo", 1, result, 1)
    assert row["cohort_cqt_checks"] is None and row["cohort_mean_tat_seconds"] is None
