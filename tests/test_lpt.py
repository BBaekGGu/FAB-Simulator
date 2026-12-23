"""LPT dispatch in the V1 production engine."""
import sqlite3

import pytest

from Data.config import SimConfig
from FAB_Model.dispatch_policy import lpt
from FAB_Model.equipment import ToolGroup
from FAB_Model.route import Route, RouteStep
from Simulation_Engine.sim_env import FabSimulation
from test_simulator import model, release, run
from test_maintenance import failure, fixed_pm
from helpers import lot


def lpt_data():
    groups = [ToolGroup("A", "A", 1)]
    routes = [RouteStep(1, "A", mean=2), RouteStep(1, "A", mean=6),
              RouteStep(1, "A", mean=6)]
    data = model([routes[0]], groups,
                 [release(product="short", route="R"),
                  release(product="long1", route="R2"),
                  release(product="long2", route="R3")])
    data.routes["R2"] = Route("R2", [routes[1]])
    data.routes["R3"] = Route("R3", [routes[2]])
    return data


def test_lpt_expected_wafer_duration_and_fifo_tie():
    short = lot("short", group="A", wafers=2)
    long = lot("long", group="A", wafers=4)
    for item in (short, long):
        item.route = Route("R", [RouteStep(1, "A", unit="Wafer", mean=3, cascade_interval=2)])
        item.queue_time = 0
    class Equipment:
        group = ToolGroup("A", "A", 1, kind="cascading")
    assert lpt(None, long, Equipment(), None)[0] == -9
    assert lpt(None, short, Equipment(), None)[0] == -5
    short.queue_time, long.queue_time = 2, 3
    long.wafers = 2
    assert lpt(None, short, Equipment(), None) < lpt(None, long, Equipment(), None)


def test_v1_lpt_longest_first_and_resumes_after_failure(tmp_path):
    data = lpt_data()
    data.breakdown = [failure("A", .5, 1)]
    _, events, _, _ = run(tmp_path, data, duration=20, policy="lpt", enable_breakdown=True)
    starts = [(e["lot_id"], e["time"]) for e in events if e["event"] == "STEP_IN"]
    ends = [(e["lot_id"], e["time"]) for e in events if e["event"] == "PROCESS_END"]
    assert starts == [("L00000002", 0), ("L00000003", 7), ("L00000001", 13)]
    assert [t for _, t in ends] == [7, 13, 15]


def test_lpt_skips_long_lot_that_cannot_fit_before_pm(tmp_path):
    data = lpt_data()
    data.pm = [fixed_pm("A", 5, 2)]
    _, events, _, _ = run(tmp_path, data, duration=25, policy="lpt", enable_breakdown=False)
    starts = [(e["lot_id"], e["time"]) for e in events if e["event"] == "STEP_IN"]
    assert starts == [("L00000001", 0), ("L00000002", 7), ("L00000003", 13)]


