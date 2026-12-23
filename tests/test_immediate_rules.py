"""Time-table checks for FIFO, CQT and dataset ranking with machine failures."""
import pytest

from FAB_Model.equipment import ToolGroup
from FAB_Model.route import Route, RouteStep
from test_simulator import model, release, run
from test_maintenance import failure, fixed_pm
from Data.config import SimConfig
from Simulation_Engine.sim_env import FabSimulation
import sqlite3


@pytest.mark.parametrize("policy,expected", [
    ("fifo", ["L00000001", "L00000002", "L00000003"]),
    ("cqt", ["L00000002", "L00000003", "L00000001"]),
    ("dataset", ["L00000002", "L00000003", "L00000001"]),
])
def test_immediate_policy_priorities_and_failure_resume(tmp_path, policy, expected):
    groups = [ToolGroup("D", "D", 400, location="Delay"), ToolGroup("G", "A", 1)]
    specs = [release(product="P1", route="R", priority=1),
             release(product="P2", route="R2", priority=9),
             release(product="P3", route="R3", priority=4)]
    def steps(limit):
        return [RouteStep(1, "D", mean=0, cqt_target=2, cqt_limit=limit),
                RouteStep(2, "G", mean=1)]
    data = model(steps(5), groups, specs)
    data.routes["R2"], data.routes["R3"] = Route("R2", steps(2)), Route("R3", steps(3))
    data.breakdown = [failure("G", .5, 1)]
    _, events, _, _ = run(tmp_path, data, duration=10, model_version="v1", policy=policy,
                          enable_pm=True, enable_breakdown=True)
    starts = [(e["lot_id"], e["time"]) for e in events if e["event"] == "STEP_IN" and e["eqp_id"] == "G_001"]
    ends = [(e["lot_id"], e["time"]) for e in events if e["event"] == "PROCESS_END" and e["eqp_id"] == "G_001"]
    assert [lot for lot, _ in starts] == expected
    assert [time for _, time in starts] == [0, 2, 3]
    assert [lot for lot, _ in ends] == expected
    assert [time for _, time in ends] == [2, 3, 4]


def test_fifo_immediate_skips_job_that_cannot_fit_before_pm(tmp_path):
    data = model([RouteStep(1, "G", mean=6)], [ToolGroup("G", "A", 1)],
                 [release(product="P"), release(product="Q", route="R2")])
    data.routes["R2"] = Route("R2", [RouteStep(1, "G", mean=2)])
    data.pm = [fixed_pm("G", 5, 2)]
    _, events, _, _ = run(tmp_path, data, duration=25, model_version="v1", policy="fifo",
                          enable_pm=True, enable_breakdown=False)
    starts = [(e["lot_id"], e["time"]) for e in events if e["event"] == "STEP_IN"]
    assert starts == [("L00000002", 0), ("L00000001", 7)]


