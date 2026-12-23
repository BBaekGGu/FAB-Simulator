import csv
import json
import sqlite3
import sys

from Analysis.experiment_output import create_experiment, write_results
from FAB_Model.equipment import ToolGroup
from FAB_Model.route import RouteStep
from scripts import warmup_diagnostics
from test_simulator import model, release


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def test_repeated_v1_diagnostics_preserves_each_run(tmp_path, monkeypatch):
    dataset = tmp_path / "input.xlsx"
    dataset.write_bytes(b"test input")
    data = model([RouteStep(1, "G", mean=2)], [ToolGroup("G", "A", 1)], [release()])

    class Loader:
        def __init__(self, path, release_mode):
            assert release_mode == "variable"

        def load(self):
            return data

    monkeypatch.setattr(warmup_diagnostics, "DataLoader", Loader)
    monkeypatch.setattr(sys, "argv", ["warmup_diagnostics.py", "--v1", "--no-breakdown", "--data", str(dataset),
                                    "--output", str(tmp_path / "out"), "--days", "0.0002",
                                    "--policies", "fifo", "cqt",
                                    "--replications", "2", "--seed", "1"])
    assert warmup_diagnostics.main() == 0
    experiment = next((tmp_path / "out").iterdir())
    for policy in ("fifo", "cqt"):
        for seed in (1, 2):
            folder = experiment / "runs" / policy / f"seed_{seed:03d}"
            assert (folder / "daily.csv").exists()
            assert json.loads((folder / "run_info.json").read_text(encoding="utf-8"))["run_status"] == "complete"
    metadata = json.loads((experiment / "experiment_config.json").read_text(encoding="utf-8"))
    assert metadata["seeds"] == [1, 2] and len(metadata["dataset_sha256"]) == 64
    assert metadata["config"]["release_mode"] == "variable"
    assert create_experiment(tmp_path / "out", "v1") != experiment


def test_summary_keeps_observation_window_but_excludes_unfinished_cohort(tmp_path):
    rows = [{"policy": "fifo", "seed": 1, "run_status": "complete", "cohort_all_lots_completed": True,
             "completed_lots": 2, "cohort_mean_tat_seconds": 10},
            {"policy": "fifo", "seed": 2, "run_status": "complete", "cohort_all_lots_completed": True,
             "completed_lots": 4, "cohort_mean_tat_seconds": 20},
            {"policy": "fifo", "seed": 3, "run_status": "drain_limit_reached", "cohort_all_lots_completed": False,
             "completed_lots": 99, "cohort_mean_tat_seconds": 999},
            {"policy": "fifo", "seed": 4, "run_status": "failed"}]
    write_results(tmp_path, rows, ["fifo"])
    summary = read_csv(tmp_path / "summary.csv")[0]
    assert (summary["n_attempted"], summary["n_complete"], summary["n_other"]) == ("4", "2", "2")
    assert summary["n_observation_valid"] == "3" and summary["n_cohort_complete"] == "2"
    assert summary["completed_lots_mean"] == "35"
    assert summary["cohort_mean_tat_seconds_mean"] == "15"
    assert summary["mean_tat_seconds_n"] == "0" and summary["mean_tat_seconds_mean"] == ""
