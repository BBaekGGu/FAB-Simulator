"""Hand-checkable V1 breakdown, PM, recovery, and CQT timelines."""
import csv
from pathlib import Path

import pytest

from Data.config import SimConfig
from Data.data_loader import MaintenanceSpec
from FAB_Model.equipment import ToolGroup
from FAB_Model.route import RouteStep
from Simulation_Engine.sim_env import FabSimulation
from test_simulator import model, release, run, times


def failure(group, first, repair, interval=1000):
    return MaintenanceSpec("F_" + group, "toolgroup", group, False, interval, first,
                           "constant", repair, first_distribution="constant", interval_distribution="constant")


def fixed_pm(group, first, duration, interval=1000):
    return MaintenanceSpec("P_" + group, "toolgroup", group, False, interval, first,
                           "constant", duration, first_distribution="constant")


def maintenance_run(tmp_path, data, duration=30, **kwargs):
    return run(tmp_path, data, duration=duration, enable_pm=True,
               enable_breakdown=True, policy="edd", **kwargs)


def test_failure_pauses_process_and_repair_is_recorded(tmp_path):
    data = model([RouteStep(1, "G", mean=10)])
    data.breakdown = [failure("G", 4, 3)]
    result, events, states, _ = maintenance_run(tmp_path, data)
    assert times(events, "BREAKDOWN_DUE") == [4]
    assert times(events, "BREAKDOWN_START") == [4]
    assert times(events, "BREAKDOWN_END") == [7]
    assert times(events, "PROCESS_END") == [13]
    assert result["completed_lots"] == 1
    assert result["breakdown_started_count"] == 1 and result["breakdown_equipment_seconds"] == 3
    assert [(s["start"], s["end"]) for s in states if s["state"] == "BREAKDOWN"] == [(4, 7)]
    assert sum(s["end"] - s["start"] for s in states if s["state"] == "PROCESSING") == 10
    assert not (Path(result["output_directory"]) / "gantt.html").exists()


@pytest.mark.parametrize("failure_at", [2, 5, 11])
def test_failure_pauses_setup_loading_and_unloading(tmp_path, failure_at):
    data = model([RouteStep(1, "G", mean=4, setup="S", setup_when="always", setup_time=4)],
                 [ToolGroup("G", "A", 1, loading=2, unloading=3)])
    data.breakdown = [failure("G", failure_at, 3)]
    _, events, states, _ = maintenance_run(tmp_path, data)
    assert times(events, "LOT_COMPLETE") == [16]
    assert times(events, "BREAKDOWN_START") == [failure_at]
    for phase, expected in (("SETUP", 4), ("LOADING", 2), ("PROCESSING", 4), ("UNLOADING", 3)):
        assert sum(s["end"] - s["start"] for s in states if s["state"] == phase) == expected


def test_pm_due_during_repair_runs_before_job_resumes(tmp_path):
    data = model([RouteStep(1, "G", mean=10)])
    data.pm = [fixed_pm("G", 11, 2)]
    data.breakdown = [failure("G", 4, 8)]
    _, events, _, _ = maintenance_run(tmp_path, data)
    assert times(events, "BREAKDOWN_START") == [4]
    assert times(events, "BREAKDOWN_END") == [12]
    assert times(events, "PM_DUE") == [11]
    assert times(events, "PM_START") == [12]
    assert times(events, "PM_END") == [14]
    assert times(events, "PROCESS_END") == [20]


def test_pm_interrupts_a_job_delayed_past_its_planned_end_by_repair(tmp_path):
    data = model([RouteStep(1, "G", mean=10)])
    data.pm = [fixed_pm("G", 11, 2)]
    data.breakdown = [failure("G", 4, 3)]
    _, events, states, _ = maintenance_run(tmp_path, data)
    assert times(events, "BREAKDOWN_END") == [7]
    assert times(events, "PM_START") == [11] and times(events, "PM_END") == [13]
    assert times(events, "PROCESS_END") == [15]
    assert sum(s["end"] - s["start"] for s in states if s["state"] == "PROCESSING") == 10


def test_job_ending_exactly_at_pm_boundary_completes_before_pm(tmp_path):
    data = model([RouteStep(1, "G", mean=5)])
    data.pm = [fixed_pm("G", 5, 2)]
    _, events, _, _ = maintenance_run(tmp_path, data)
    assert times(events, "PROCESS_END") == [5]
    assert times(events, "LOT_COMPLETE") == [5]
    assert times(events, "PM_START") == [5]


def test_fixed_pm_windows_keep_original_due_times_during_a_long_repair(tmp_path):
    data = model([RouteStep(1, "G", mean=1)])
    data.pm = [fixed_pm("G", 5, 2, interval=10)]
    data.breakdown = [failure("G", 3, 25)]
    _, events, _, _ = maintenance_run(tmp_path, data, duration=40)
    assert times(events, "PM_DUE") == [5, 15, 25, 35]
    assert times(events, "PM_START") == [28, 30, 32, 35]
    assert times(events, "PM_END") == [30, 32, 34, 37]


def test_counter_pm_waits_for_unloading_after_breakdown(tmp_path):
    data = model([RouteStep(1, "G", mean=2)],
                 [ToolGroup("G", "A", 1, unloading=1)], [release(count=2)])
    data.pm = [MaintenanceSpec("counter", "toolgroup", "G", True, 1000, 1,
                               "constant", 3, first_distribution="constant")]
    data.breakdown = [failure("G", 1, 2)]
    _, events, _, _ = maintenance_run(tmp_path, data)
    assert times(events, "PROCESS_END") == [4, 10]
    assert times(events, "PM_START") == [5]
    assert times(events, "PM_END") == [8]
    assert times(events, "STEP_IN") == [0, 8]


def test_failure_due_during_pm_is_repaired_after_pm(tmp_path):
    data = model([RouteStep(1, "G", mean=2)], releases=[release(), release(start=6)])
    data.pm = [fixed_pm("G", 5, 5)]
    data.breakdown = [failure("G", 7, 3)]
    _, events, _, _ = maintenance_run(tmp_path, data)
    assert times(events, "PM_START") == [5]
    assert times(events, "BREAKDOWN_DUE") == [7]
    assert times(events, "PM_END") == [10]
    assert times(events, "BREAKDOWN_START") == [10]
    assert times(events, "BREAKDOWN_END") == [13]
    assert times(events, "STEP_IN") == [0, 13]


def test_simultaneous_pm_and_failure_runs_pm_first(tmp_path):
    data = model([RouteStep(1, "G", mean=1)], releases=[release(), release(start=5)])
    data.pm = [fixed_pm("G", 5, 2)]
    data.breakdown = [failure("G", 5, 3)]
    _, events, _, _ = maintenance_run(tmp_path, data)
    assert times(events, "PM_START") == [5]
    assert times(events, "PM_END") == [7]
    assert times(events, "BREAKDOWN_START") == [7]
    assert times(events, "BREAKDOWN_END") == [10]
    assert times(events, "STEP_IN") == [0, 10]


def test_multiple_failure_clocks_during_pm_are_serviced_separately(tmp_path):
    from dataclasses import replace
    data = model([RouteStep(1, "G", mean=1)], releases=[release(), release(start=6)])
    data.pm = [fixed_pm("G", 5, 5)]
    data.breakdown = [failure("G", 7, 3), replace(failure("G", 8, 4), name="F_G_2")]
    _, events, _, _ = maintenance_run(tmp_path, data)
    assert times(events, "BREAKDOWN_DUE") == [7, 8]
    assert times(events, "BREAKDOWN_START") == [10, 13]
    assert times(events, "BREAKDOWN_END") == [13, 17]
    assert times(events, "STEP_IN") == [0, 17]


def test_new_failure_interval_begins_after_repair(tmp_path):
    data = model([RouteStep(1, "G", mean=1)], releases=[release(start=20)])
    data.breakdown = [failure("G", 2, 3, interval=4)]
    _, events, _, _ = maintenance_run(tmp_path, data, duration=13)
    assert times(events, "BREAKDOWN_START") == [2, 9]
    assert times(events, "BREAKDOWN_END") == [5, 12]


def test_cqt_continues_during_destination_repair(tmp_path):
    data = model([RouteStep(1, "A", mean=2, cqt_target=2, cqt_limit=3),
                  RouteStep(2, "B", mean=2)],
                 [ToolGroup("A", "A", 1), ToolGroup("B", "B", 1)])
    data.breakdown = [failure("B", 1, 6)]
    result, events, _, _ = maintenance_run(tmp_path, data, duration=20)
    assert times(events, "CQT_START") == [2]
    assert times(events, "CQT_CHECK") == [7]
    assert next(e for e in events if e["event"] == "CQT_CHECK")["value"] == 5
    assert result["cqt_violations"] == 1


def test_cqt_checks_after_pm_when_loading_ends_at_pm_boundary(tmp_path):
    data = model([RouteStep(1, "A", mean=0, cqt_target=2, cqt_limit=11),
                  RouteStep(2, "B", mean=5)],
                 [ToolGroup("A", "A", 1), ToolGroup("B", "B", 1, loading=2)])
    data.pm = [fixed_pm("B", 10, 2)]
    data.breakdown = [failure("B", 1, 8)]
    result, events, _, _ = maintenance_run(tmp_path, data, duration=25)
    assert times(events, "PM_START") == [10] and times(events, "PM_END") == [12]
    assert times(events, "CQT_CHECK") == [12]
    assert result["cqt_violations"] == 1


def test_maintenance_diagnostics_records_outage_without_gantt_or_sqlite(tmp_path):
    data = model([RouteStep(1, "G", mean=10)])
    data.breakdown = [failure("G", 4, 3)]
    cfg = SimConfig(enable_breakdown=True, duration=20,
                    warmup_diagnostics=True, output_dir=tmp_path)
    result = FabSimulation(cfg, data).run()
    folder = Path(result["output_directory"])
    with (folder / "daily.csv").open(encoding="utf-8-sig", newline="") as f:
        row = next(csv.DictReader(f))
    assert int(row["breakdown_due_count"]) == 1
    assert int(row["breakdown_started_count"]) == 1
    assert float(row["breakdown_equipment_seconds"]) == 3
    assert float(row["processing_utilization"]) == pytest.approx(.5)
    assert not list(tmp_path.rglob("*.sqlite"))
    assert not list(tmp_path.rglob("gantt*"))


def test_maintenance_without_failure_events_matches_failure_free_operation(tmp_path):
    data = model([RouteStep(1, "G", mean=2)], [ToolGroup("G", "A", 1)], [release(count=5)])
    data.pm = [fixed_pm("G", 5, 2)]
    _, events1, _, _ = run(tmp_path / "s1", data, duration=20, enable_pm=True, enable_breakdown=False, policy="edd")
    _, events2, _, _ = maintenance_run(tmp_path / "s2", data, duration=20)
    for event in ("STEP_IN", "PROCESS_END", "LOT_COMPLETE", "PM_START", "PM_END"):
        assert times(events1, event) == times(events2, event)


def test_diagnostics_splits_outage_across_midnight_and_delayed_pm(tmp_path):
    data = model([RouteStep(1, "G", mean=1)])
    data.pm = [fixed_pm("G", 86402, 2, interval=1_000_000)]
    data.breakdown = [failure("G", 86399, 4, interval=1_000_000)]
    cfg = SimConfig(enable_breakdown=True, duration=86410,
                    warmup_diagnostics=True, output_dir=tmp_path)
    folder = Path(FabSimulation(cfg, data).run()["output_directory"])
    with (folder / "daily.csv").open(encoding="utf-8-sig", newline="") as f:
        day1, day2 = list(csv.DictReader(f))
    assert float(day1["breakdown_equipment_seconds"]) == 1
    assert float(day2["breakdown_equipment_seconds"]) == 3
    assert int(day1["breakdown_started_count"]) == 1
    assert int(day2["breakdown_completed_count"]) == 1
    assert float(day1["pm_equipment_seconds"]) == 0
    assert float(day2["pm_equipment_seconds"]) == 2
    assert int(day2["pm_started_count"]) == 1
