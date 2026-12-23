"""Cascading lot overlap in the V1 production engine."""
import pytest
from FAB_Model.equipment import ToolGroup
from FAB_Model.route import Route, RouteStep
from test_simulator import model, release, run, times
from test_maintenance import failure, fixed_pm


def run_case(tmp_path, breakdowns, unit, process, interval, wafers, count, *, failures=(), pm=()):
    step = RouteStep(1, 'G', unit=unit, mean=process, cascade_interval=interval)
    group = ToolGroup('G', 'A', 1, kind='cascading')
    data = model([step], [group], [release(count=count, wafers=wafers)])
    data.breakdown, data.pm = list(failures), list(pm)
    _, events, _, _ = run(tmp_path, data, duration=50, enable_pm=True, enable_breakdown=breakdowns)
    return events


@pytest.mark.parametrize('breakdowns', [False, True])
@pytest.mark.parametrize('unit,process,interval,wafers,count,starts,ends', [
    ('Wafer', 3, 1, 4, 2, [0, 4], [6, 10]),
    ('Lot', 10, 3, 25, 3, [0, 3, 6], [10, 13, 16]),
])
def test_cascade_timeline(tmp_path, breakdowns, unit, process, interval, wafers, count, starts, ends):
    events = run_case(tmp_path, breakdowns, unit, process, interval, wafers, count)
    assert times(events, 'STEP_IN') == starts
    assert times(events, 'PROCESS_END') == ends


def test_failure_suspends_all_overlapping_lots_and_entry_gate(tmp_path):
    events = run_case(tmp_path, True, 'Lot', 10, 3, 25, 3, failures=[failure('G', 5, 3)])
    assert times(events, 'STEP_IN') == [0, 3, 9]
    assert times(events, 'PROCESS_END') == [13, 16, 19]


def test_does_not_start_overlapping_lot_across_fixed_pm(tmp_path):
    events = run_case(tmp_path, False, 'Lot', 10, 3, 25, 3, pm=[fixed_pm('G', 12, 4)])
    assert times(events, 'STEP_IN') == [0, 16, 19]
    assert times(events, 'PROCESS_END') == [10, 26, 29]


def test_different_setup_waits_until_pipeline_is_empty(tmp_path):
    first = RouteStep(1, 'G', unit='Lot', mean=10, cascade_interval=3, setup='A', setup_time=0)
    second = RouteStep(1, 'G', unit='Lot', mean=10, cascade_interval=3, setup='B', setup_time=2)
    data = model([first], [ToolGroup('G', 'A', 1, kind='cascading')],
                 [release(product='P', route='R'), release(product='Q', route='R2')])
    data.routes['R2'] = Route('R2', [second])
    _, events, _, _ = run(tmp_path, data, duration=40, enable_pm=True, enable_breakdown=True)
    assert times(events, 'STEP_IN') == [0, 12]
    assert times(events, 'PROCESS_END') == [10, 22]
