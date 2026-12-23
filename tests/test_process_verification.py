"""Deterministic event timelines for the SMT2020 LVHM process model.

Transport is zero-time Level 4 unless a test explicitly supplies a delay. These
checks verify the declared rules, not a calibration against a real fab.
"""
from dataclasses import replace

import openpyxl
import pytest

from Data.config import SimConfig
from Data.data_loader import DataLoader
from Data.data_loader import MaintenanceSpec
from FAB_Model.equipment import ToolGroup
from FAB_Model.route import RouteStep
from test_simulator import model, release, run, times


def failures(target, first, repair):
    return MaintenanceSpec("FAIL_" + target, "toolgroup", target, False,
                           1000, first, "constant", repair)


def events_by_lot(events, event):
    return {e["lot_id"]: e["time"] for e in events if e["event"] == event}


def test_table_one_machine_two_lots_wait_and_time_conservation(tmp_path):
    data = model([RouteStep(1, "G", unit="Wafer", mean=3)],
                 [ToolGroup("G", "A", 1, loading=2, unloading=1)],
                 [release(count=2, wafers=2)])
    result, events, states, _ = run(tmp_path, data, duration=30)
    assert times(events, "STEP_IN") == [2, 11]
    assert times(events, "PROCESS_END") == [8, 17]
    assert times(events, "LOT_COMPLETE") == [9, 18]
    assert result["completed_lots"] == 2
    assert result["processing_utilization"] == pytest.approx(12 / 30)
    assert sum(s["end"] - s["start"] for s in states) == 30


def test_table_two_machines_process_two_lots_concurrently(tmp_path):
    data = model([RouteStep(1, "G", mean=10)],
                 [ToolGroup("G", "A", 2)], [release(count=3)])
    _, events, _, _ = run(tmp_path, data, duration=40)
    assert times(events, "STEP_IN") == [0, 0, 10]
    assert times(events, "LOT_COMPLETE") == [10, 10, 20]
    assert len({e["eqp_id"] for e in events if e["event"] == "STEP_IN" and e["time"] == 0}) == 2


@pytest.mark.parametrize("lots,expected_complete,expected_remaining", [(4, 0, 4), (5, 5, 0), (6, 6, 0), (7, 6, 1)])
def test_batch_wafer_minimum_maximum_and_wip(tmp_path, lots, expected_complete, expected_remaining):
    data = model([RouteStep(1, "G", unit="Batch", mean=10, batch_min=125, batch_max=150)],
                 [ToolGroup("G", "A", 1, kind="batch")], [release(count=lots, wafers=25)])
    result, events, _, _ = run(tmp_path, data, duration=40)
    assert result["completed_lots"] == expected_complete
    assert result["wip_lots"] == expected_remaining
    assert times(events, "STEP_IN") == [0] * expected_complete
    assert times(events, "LOT_COMPLETE") == [10] * expected_complete


def test_batch_does_not_wait_for_late_maximum(tmp_path):
    data = model([RouteStep(1, "G", unit="Batch", mean=10, batch_min=125, batch_max=150)],
                 [ToolGroup("G", "A", 1, kind="batch")],
                 [release(count=5, wafers=25), release(wafers=25, start=2)])
    result, events, _, _ = run(tmp_path, data, duration=40)
    assert times(events, "STEP_IN") == [0] * 5
    assert result["completed_lots"] == 5 and result["wip_lots"] == 1


def test_batch_different_products_do_not_combine(tmp_path):
    data = model([RouteStep(1, "G", unit="Batch", mean=10, batch_min=125, batch_max=150)],
                 [ToolGroup("G", "A", 1, kind="batch")],
                 [release(count=4, wafers=25, product="P"), release(wafers=25, product="Q")])
    result, events, _, _ = run(tmp_path, data, duration=40)
    assert result["completed_lots"] == 0 and result["wip_lots"] == 5
    assert not times(events, "STEP_IN")


def test_cascading_three_wafer_lots_gate_and_overlap(tmp_path):
    data = model([RouteStep(1, "G", unit="Wafer", mean=10, cascade_interval=2)],
                 [ToolGroup("G", "A", 1, kind="cascading")], [release(count=3, wafers=3)])
    result, events, _, _ = run(tmp_path, data, duration=40)
    assert times(events, "STEP_IN") == [0, 6, 12]
    assert times(events, "PROCESS_END") == [14, 20, 26]
    assert result["processing_utilization"] == pytest.approx(26 / 40)


def test_cascading_lot_unit_gate(tmp_path):
    data = model([RouteStep(1, "G", unit="Lot", mean=10, cascade_interval=3)],
                 [ToolGroup("G", "A", 1, kind="cascading")], [release(count=3, wafers=25)])
    _, events, _, _ = run(tmp_path, data, duration=40)
    assert times(events, "STEP_IN") == [0, 3, 6]
    assert times(events, "PROCESS_END") == [10, 13, 16]


def test_cascading_nonzero_loading_records_current_rule(tmp_path):
    # Documents the implemented start-to-gate, then loading assumption. The
    # SMT2020 reference's continuous-cascade loading convention still requires
    # external calibration; this test does not claim equivalence to it.
    data = model([RouteStep(1, "G", unit="Wafer", mean=10, cascade_interval=2)],
                 [ToolGroup("G", "A", 1, kind="cascading", loading=2, unloading=3)],
                 [release(count=2, wafers=3)])
    _, events, _, _ = run(tmp_path, data, duration=40)
    assert times(events, "STEP_IN") == [2, 10]
    assert times(events, "PROCESS_END") == [16, 24]
    assert times(events, "LOT_COMPLETE") == [19, 27]


def test_v1_avoids_starting_work_that_overlaps_fixed_pm(tmp_path):
    data = model([RouteStep(1, "G", mean=10)],
                 [ToolGroup("G", "A", 1, unloading=2)], [release(count=2)])
    data.pm = [MaintenanceSpec("PM_G", "toolgroup", "G", False, 1000, 5, "constant", 3)]
    _, events, states, _ = run(tmp_path, data, duration=40, enable_pm=True)
    assert times(events, "PM_START") == [5]
    assert times(events, "PM_END") == [8]
    assert times(events, "STEP_IN") == [8, 20]
    assert [(s["start"], s["end"]) for s in states if s["state"] == "PM_DOWN"] == [(5, 8)]


def test_counter_pm_due_after_wafer_threshold(tmp_path):
    data = model([RouteStep(1, "G", mean=5)], releases=[release(count=2, wafers=25)])
    data.pm = [MaintenanceSpec("PM_COUNT", "toolgroup", "G", True, 1000, 25, "constant", 3)]
    _, events, _, _ = run(tmp_path, data, duration=30, enable_pm=True)
    assert times(events, "PM_DUE") == [5]
    assert times(events, "PM_START") == [5]
    assert times(events, "PM_END") == [8]
    assert times(events, "STEP_IN") == [0, 8]


def test_breakdown_interrupts_processing_and_resumes_remaining_time(tmp_path):
    data = model([RouteStep(1, "G", mean=10)])
    data.breakdown = [failures("G", 4, 3)]
    result, events, states, _ = run(tmp_path, data, duration=30, enable_breakdown=True)
    assert times(events, "BREAKDOWN_START") == [4]
    assert times(events, "BREAKDOWN_END") == [7]
    assert times(events, "PROCESS_END") == [13]
    assert result["processing_utilization"] == pytest.approx(10 / 30)
    assert [(s["start"], s["end"]) for s in states if s["state"] == "BREAKDOWN"] == [(4, 7)]


def test_failure_during_pm_waits_for_pm_then_repairs(tmp_path):
    data = model([RouteStep(1, "G", mean=1)])
    data.pm = [MaintenanceSpec("PM_G", "toolgroup", "G", False, 1000, 5, "constant", 5)]
    data.breakdown = [failures("G", 7, 3)]
    _, events, states, _ = run(tmp_path, data, duration=30, enable_pm=True, enable_breakdown=True)
    assert times(events, "PM_START") == [5]
    assert times(events, "PM_END") == [10]
    assert times(events, "BREAKDOWN_START") == [10]
    assert times(events, "BREAKDOWN_END") == [13]
    intervals = [(s["state"], s["start"], s["end"]) for s in states if s["state"] in ("PM_DOWN", "BREAKDOWN")]
    assert intervals == [("PM_DOWN", 5, 10), ("BREAKDOWN", 10, 13)]


def test_table_processing_and_failure_resume(tmp_path):
    data = model([RouteStep(1, "G", mean=10)])
    data.breakdown = [failures("G", 4, 3)]
    result, events, _, _ = run(tmp_path, data, duration=30, enable_breakdown=True)
    assert times(events, "STEP_IN") == [0]
    assert times(events, "BREAKDOWN_START") == [4]
    assert times(events, "BREAKDOWN_END") == [7]
    assert times(events, "LOT_COMPLETE") == [13]
    assert result["completed_lots"] == 1


def test_cqt_exact_limit_is_not_violation(tmp_path):
    data = model([RouteStep(1, "A", mean=5, cqt_target=2, cqt_limit=2),
                  RouteStep(2, "B", mean=5)],
                 [ToolGroup("A", "A", 1), ToolGroup("B", "B", 1, loading=2)])
    result, events, _, _ = run(tmp_path, data, duration=30)
    check = next(e for e in events if e["event"] == "CQT_CHECK")
    assert (check["time"], check["value"]) == (7, 2)
    assert result["cqt_checks"] == 1 and result["cqt_violations"] == 0


@pytest.mark.parametrize("failure_group,expected_start,expected_check,expected_elapsed,violations",
                         [("A", 9, 11, 2, 0), ("B", 5, 11, 6, 1)])
def test_cqt_breakdown_before_and_after_source_completion(tmp_path, failure_group,
                                                          expected_start, expected_check,
                                                          expected_elapsed, violations):
    data = model([RouteStep(1, "A", mean=5, cqt_target=2, cqt_limit=5),
                  RouteStep(2, "B", mean=5)],
                 [ToolGroup("A", "A", 1), ToolGroup("B", "B", 1, loading=2)])
    data.breakdown = [failures(failure_group, 2 if failure_group == "A" else 6, 4)]
    result, events, _, _ = run(tmp_path, data, duration=30, enable_breakdown=True)
    start = next(e for e in events if e["event"] == "CQT_START")
    check = next(e for e in events if e["event"] == "CQT_CHECK")
    assert start["time"] == expected_start
    assert (check["time"], check["value"]) == (expected_check, expected_elapsed)
    assert result["cqt_checks"] == 1 and result["cqt_violations"] == violations
    if violations:
        violation = next(e for e in events if e["event"] == "CQT_VIOLATION")
        assert violation["value"] == 1


@pytest.fixture(scope="module")
def lvhm():
    return DataLoader(SimConfig().excel_path).load()


def test_real_excel_sample_rows_preserve_units_and_batch_fields(lvhm):
    workbook = openpyxl.load_workbook(SimConfig().excel_path, read_only=True, data_only=True)
    try:
        sheet = workbook["Route_Product_1"]
        sheet.reset_dimensions()
        rows = {}
        for raw in sheet.iter_rows(values_only=True):
            try:
                number = int(raw[1])
            except (TypeError, ValueError):
                continue
            if number in (1, 2, 11, 175):
                rows[number] = raw
            if len(rows) == 4:
                break
        steps = {s.number: s for s in lvhm.routes["Route_Product_1"].steps}
        assert set(rows) == {1, 2, 11, 175}
        for number, raw in rows.items():
            step = steps[number]
            assert step.toolgroup == raw[4]
            assert step.unit == raw[5]
            assert raw[9] == "min"
            assert step.mean == pytest.approx(raw[7] * 60)
            assert step.offset == pytest.approx(raw[8] * 60)
        assert (steps[1].batch_min, steps[1].batch_max) == (75, 100)
        assert (steps[175].batch_min, steps[175].batch_max) == (125, 150)
        assert rows[2][11] == "min"
        assert steps[2].cascade_interval == pytest.approx(rows[2][10] * 60)
    finally:
        workbook.close()


@pytest.mark.parametrize("step_no,lot_count,expected_processing,expected_total", [
    (1, 4, 26424, 26544), (2, 1, 1299.6, 1419.6), (11, 1, 3258, 3378)])
def test_real_lvhm_step_deterministic_mean_timeline(tmp_path, lvhm, step_no,
                                                     lot_count, expected_processing, expected_total):
    source = next(s for s in lvhm.routes["Route_Product_1"].steps if s.number == step_no)
    group = lvhm.groups[source.toolgroup]
    # Keep the actual LVHM processing-unit, mean, lot size, loading/unloading,
    # and batch/cascade parameters; remove sampling randomness for an oracle.
    step = replace(source, number=1, distribution="constant", offset=0,
                   ltl_step=None, rework_probability=0, rework_step=None,
                   cqt_target=None, sampling_probability=100)
    one_tool = ToolGroup(group.name, group.area, 1, kind=group.kind,
                         loading=group.loading, unloading=group.unloading)
    data = model([step], [one_tool], [release(count=lot_count, wafers=25)])
    result, events, _, _ = run(tmp_path, data, duration=30000)
    assert result["completed_lots"] == lot_count
    starts, ends = times(events, "STEP_IN"), times(events, "PROCESS_END")
    assert starts == pytest.approx([60] * lot_count)
    assert ends == pytest.approx([60 + expected_processing] * lot_count)
    assert times(events, "LOT_COMPLETE") == pytest.approx([expected_total] * lot_count)
