"""Compare compact warm-up aggregates with the ordinary detailed event log."""
import csv
import sqlite3
from pathlib import Path

import pytest

from Data.config import SimConfig
from FAB_Model.equipment import ToolGroup
from FAB_Model.route import Route, RouteStep
from Simulation_Engine.sim_env import FabSimulation
from test_simulator import model, release, run
from test_maintenance import failure, fixed_pm


def read_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def test_daily_aggregates_match_full_log_across_day_boundaries(tmp_path):
    data = model([RouteStep(1, "G", mean=90000, cqt_target=2, cqt_limit=10),
                  RouteStep(2, "G", mean=10)], [ToolGroup("G", "A", 1)],
                 [release(), release(start=86400), release(start=172800)])
    duration = 2.5 * 86400
    _, events, states, _ = run(tmp_path / "full", data, duration=duration,
                               enable_pm=True, policy="edd")
    config = SimConfig(enable_breakdown=False, duration=duration,
                       policy="edd", warmup_diagnostics=True, output_dir=tmp_path / "light")
    result = FabSimulation(config, data).run()
    folder = Path(result["output_directory"])
    daily = read_rows(folder / "daily.csv")
    group = read_rows(folder / "toolgroups_daily.csv")
    products = read_rows(folder / "products_daily.csv")
    assert len(daily) == len(group) == len(products) == 3
    assert [float(row["day_end"]) for row in daily] == [1, 2, 2.5]
    for row, grow, prow in zip(daily, group, products):
        a, b = float(row["start_seconds"]), float(row["end_seconds"])
        released = [e for e in events if e["event"] == "LOT_RELEASE" and a <= e["time"] < b]
        completed = [e for e in events if e["event"] == "LOT_COMPLETE" and a <= e["time"] < b]
        wip = sum(e["time"] < b for e in events if e["event"] == "LOT_RELEASE") - sum(
            e["time"] < b for e in events if e["event"] == "LOT_COMPLETE")
        occupied = sum(max(0, min(s["end"], b) - max(s["start"], a))
                       for s in states if s["state"] == "PROCESSING")
        release_time = {e["lot_id"]: e["time"] for e in events if e["event"] == "LOT_RELEASE"}
        completion_time = {e["lot_id"]: e["time"] for e in events if e["event"] == "LOT_COMPLETE"}
        expected_wip_time = sum(max(0, min(completion_time.get(lot, b), b) - max(start, a))
                                for lot, start in release_time.items())
        assert int(row["released_lots"]) == len(released)
        assert int(row["completed_lots"]) == len(completed)
        assert int(row["wip_end_lots"]) == int(grow["wip_end_lots"]) == int(prow["wip_end_lots"]) == wip
        assert float(row["average_wip_lots"]) == pytest.approx(expected_wip_time / (b - a))
        assert float(row["processing_utilization"]) == pytest.approx(occupied / (b - a))
        assert float(grow["processing_utilization"]) == pytest.approx(occupied / (b - a))
        assert int(row["cqt_checks"]) == sum(e["event"] == "CQT_CHECK" and a <= e["time"] < b for e in events)
        if completed:
            assert float(row["completed_mean_tat_seconds"]) == pytest.approx(sum(e["value"] for e in completed) / len(completed))
    assert not list((tmp_path / "light").rglob("*.sqlite"))
    assert not list(folder.glob("gantt*"))
    assert not (folder / "dispatch_assignments.csv").exists()


def test_diagnostic_rejects_drain_and_live_display():
    with pytest.raises(ValueError, match="no drain"):
        SimConfig(enable_breakdown=False, warmup_diagnostics=True, drain=True).validate()


def test_cqt_pairs_split_judged_and_overdue_unjudged_timers(tmp_path):
    groups = [ToolGroup("A", "A", 2), ToolGroup("B", "A", 1), ToolGroup("C", "A", 1)]
    # The first route is judged at B twice (second lot late); the other is still waiting at C.
    data = model([RouteStep(1, "A", mean=2, cqt_target=2, cqt_limit=5), RouteStep(2, "B", mean=10)],
                 groups, [release(count=2), release(product="Q", route="R2", start=100),
                          release(product="Q", route="R2", start=101)])
    data.routes["R2"] = Route("R2", [RouteStep(1, "A", mean=2, cqt_target=2, cqt_limit=5),
                                     RouteStep(2, "C", mean=200000)])
    config = SimConfig(enable_breakdown=False, duration=86400, policy="fifo",
                       warmup_diagnostics=True, output_dir=tmp_path)
    folder = Path(FabSimulation(config, data).run()["output_directory"])
    rows = {(r["source_toolgroup"], r["target_toolgroup"]): r for r in read_rows(folder / "cqt_pairs_daily.csv")}
    assert set(rows) == {("A", "B"), ("A", "C")}
    b, c = rows[("A", "B")], rows[("A", "C")]
    assert (int(b["cqt_checks"]), int(b["cqt_violations"])) == (2, 1)
    assert float(b["elapsed_seconds_total"]) == 10 and float(b["excess_seconds_total"]) == 5
    assert (int(b["active_timers_end"]), int(b["overdue_timers_end"])) == (0, 0)
    assert (int(c["cqt_checks"]), int(c["cqt_violations"])) == (1, 0)
    assert (int(c["active_timers_end"]), int(c["overdue_timers_end"])) == (1, 1)
    daily = read_rows(folder / "daily.csv")
    assert sum(int(r["cqt_checks"]) for r in rows.values()) == int(daily[0]["cqt_checks"])
    assert sum(int(r["cqt_violations"]) for r in rows.values()) == int(daily[0]["cqt_violations"])
