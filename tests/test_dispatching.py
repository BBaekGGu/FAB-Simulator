"""Small, hand-checkable V1 dispatching and PM integration cases."""
import json
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

from Data.data_loader import MaintenanceSpec, ModelData
from FAB_Model.equipment import ToolGroup
from FAB_Model.route import Route, RouteStep
from Data.config import SimConfig
from Simulation_Engine.sim_env import FabSimulation
from Simulation_Engine.live_gantt import LiveGanttServer
from test_simulator import model, release, run, times


def calendar_pm(name, first, duration, interval=100):
    return MaintenanceSpec(name, "toolgroup", "G", False, interval, first,
                           "uniform", duration, offset=1, first_distribution="constant")


def test_v1_zero_transport_and_fixed_pm_no_overlap(tmp_path):
    data = model([RouteStep(1, "G", mean=6)], [ToolGroup("G", "A", 1)], [release()])
    data.pm = [calendar_pm("p1", 5, 3), calendar_pm("p2", 7, 4)]
    result, events, _, _ = run(tmp_path, data, duration=20, enable_pm=True)
    # [5,8) and [7,11) are concurrent fixed PMs, represented by their union.
    assert times(events, "PM_START") == [5]
    assert times(events, "PM_END") == [11]
    assert times(events, "STEP_IN") == [11]
    assert times(events, "PROCESS_END") == [17]
    trace = json.loads((Path(result["output_directory"]) / "gantt_trace.json").read_text(encoding="utf-8"))
    assert all(p["created"] == p["assignments"][0]["start"] for p in trace["plan_history"])
    assert any(p["created"] == 11 for p in trace["plan_history"])
    assert any(b["phase"] == "PM" and b["start"] == 5 and b["end"] == 11 for b in trace["bars"])
    assert any(b["phase"] == "PROCESSING" and b["start"] == 11 and b["end"] == 17 for b in trace["bars"])
    assert [5, 11, "PM_DOWN"] in trace["states"]["G_001"]
    assert [11, 17, "PROCESSING"] in trace["states"]["G_001"]
    assert trace["lots"] == [[0, 17]]
    assert (Path(result["output_directory"]) / "gantt.html").exists()


def test_v1_intertool_transport_uses_dataset(tmp_path):
    data = model([RouteStep(1, "G", mean=2), RouteStep(2, "H", mean=3)],
                 [ToolGroup("G", "A", 1), ToolGroup("H", "A", 1)], [release()])
    data.transport[("Fab", "Fab")] = ("constant", 500, 0)
    result, events, _, _ = run(tmp_path, data, duration=510, enable_pm=True)
    assert times(events, "STEP_IN") == [0, 502]
    assert times(events, "LOT_COMPLETE") == [505]
    assert result["completed_lots"] == 1


def test_v1_counter_pm_uses_processed_wafers_and_fixed_duration(tmp_path):
    data = model([RouteStep(1, "G", mean=2)], [ToolGroup("G", "A", 1)],
                 [release(count=2)])
    data.pm = [MaintenanceSpec("counter", "toolgroup", "G", True, 1, 1,
                               "uniform", 3, offset=1)]
    _, events, _, _ = run(tmp_path, data, duration=20, enable_pm=True)
    assert times(events, "PM_START")[:2] == [2, 7]
    assert times(events, "PM_END")[:2] == [5, 10]
    assert times(events, "STEP_IN") == [0, 5]




def test_lot_finishing_exactly_at_fixed_pm_boundary_is_allowed(tmp_path):
    data = model([RouteStep(1, "G", mean=5)], [ToolGroup("G", "A", 1)], [release(count=2)])
    data.pm = [calendar_pm("p1", 5, 3)]
    _, events, _, _ = run(tmp_path, data, duration=20, enable_pm=True)
    assert times(events, "STEP_IN") == [0, 8]
    assert times(events, "PROCESS_END") == [5, 13]
    assert times(events, "PM_START") == [5]
    assert times(events, "PM_END") == [8]


def test_live_gantt_http_stream_tracks_simulation_events(tmp_path, monkeypatch):
    data = model([RouteStep(1, "G", mean=6)], [ToolGroup("G", "A", 1)], [release()])
    config = SimConfig(policy="cqt", enable_pm=True,
                       enable_breakdown=False, duration=10, output_dir=tmp_path)
    fab = FabSimulation(config, data)
    monkeypatch.setattr("Simulation_Engine.live_gantt.webbrowser.open", lambda _: True)
    server = LiveGanttServer(fab.live_trace, 0)
    opener = build_opener(ProxyHandler({}))
    try:
        assert b"FAB V1" in opener.open(server.url).read()
        fab.env.run(till=3)
        fab.live_trace.publish(fab.now)
        response = json.loads(opener.open(server.url + "snapshot").read())
        assert response["time"] == 3
        assert response["released"] == 1
        assert any(bar["phase"] == "PROCESSING" and bar["open"] for bar in response["bars"])
        assert response["states"]["G_001"][-1] == [0, 3, "PROCESSING"]
        assert response["lots"] == [[0, None]]
        assert any(p["assignments"] for p in response["plans"])
        result = fab.run()
        assert (Path(result["output_directory"]) / "dispatch_assignments.csv").exists()
    finally:
        server.close()




def test_edd_selects_earlier_due_lot_from_same_time_arrivals(tmp_path):
    from datetime import timedelta
    late = release(product="late")
    early = release(product="early")
    late.due = late.start + timedelta(seconds=20)
    early.due = early.start + timedelta(seconds=10)
    data = model([RouteStep(1, "G", mean=1)], [ToolGroup("G", "A", 1)], [late, early])
    _, events, _, _ = run(tmp_path, data, duration=5, enable_pm=True, policy="edd")
    starts = [e["lot_id"] for e in events if e["event"] == "STEP_IN"]
    assert starts == ["L00000002", "L00000001"]


def test_spt_uses_total_wafer_processing_time_and_no_future_planner(tmp_path, monkeypatch):
    from FAB_Model.scheduling import DispatchSelector

    def no_future_plan(*args):
        raise AssertionError("SPT must not build a future plan")

    assert not hasattr(DispatchSelector, "build")
    data = model([RouteStep(1, "G", unit="Wafer", mean=2)],
                 [ToolGroup("G", "A", 1)],
                 [release(product="large", wafers=4), release(product="small", wafers=1)])
    result, events, _, _ = run(tmp_path, data, duration=20, enable_pm=True, policy="spt")
    starts = [(e["lot_id"], e["time"]) for e in events if e["event"] == "STEP_IN"]
    assert starts == [("L00000002", 0), ("L00000001", 2)]
    trace = json.loads((Path(result["output_directory"]) / "gantt_trace.json").read_text(encoding="utf-8"))
    assert all(p["method"] == "immediate_dispatch" and len(p["assignments"]) == 1
               and p["created"] == p["assignments"][0]["start"] for p in trace["plan_history"])


def test_edd_assigns_idle_machines_and_leaves_other_lots_in_group_queue(tmp_path, monkeypatch):
    from FAB_Model.scheduling import DispatchSelector

    def no_future_plan(*args):
        raise AssertionError("EDD must not build a future plan")

    assert not hasattr(DispatchSelector, "build")
    data = model([RouteStep(1, "G", mean=5)], [ToolGroup("G", "A", 2)], [release(count=3)])
    _, events, _, _ = run(tmp_path, data, duration=12, enable_pm=True, policy="edd")
    assigned = [(e["lot_id"], e["eqp_id"], e["time"]) for e in events if e["event"] == "ASSIGNED"]
    assert assigned == [("L00000001", "G_001", 0), ("L00000002", "G_002", 0),
                        ("L00000003", "G_001", 5)]


def test_edd_dispatches_short_feasible_lot_before_fixed_pm(tmp_path):
    from datetime import timedelta
    long = release(product="L", route="long")
    short = release(product="S", route="short")
    long.due = long.start + timedelta(seconds=10)
    short.due = short.start + timedelta(seconds=20)
    data = ModelData({"G": ToolGroup("G", "A", 1)},
                     {"long": Route("long", [RouteStep(1, "G", mean=6)]),
                      "short": Route("short", [RouteStep(1, "G", mean=2)])},
                     [long, short], transport={("Fab", "Fab"): ("constant", 0, 0)})
    data.pm = [calendar_pm("p", 5, 3)]
    _, events, _, _ = run(tmp_path, data, duration=20, enable_pm=True, policy="edd")
    assert [(e["lot_id"], e["time"]) for e in events if e["event"] == "STEP_IN"] == [
        ("L00000002", 0), ("L00000001", 8)]
    assert times(events, "PM_START") == [5]


def test_batch_starts_at_minimum_without_waiting_for_future_lot(tmp_path):
    data = model([RouteStep(1, "G", unit="Batch", mean=10, batch_min=125, batch_max=150)],
                 [ToolGroup("G", "A", 1, kind="batch")],
                 [release(count=5, wafers=25), release(wafers=25, start=1)])
    result, events, _, _ = run(tmp_path, data, duration=20, enable_pm=True, policy="edd")
    starts = [e for e in events if e["event"] == "STEP_IN"]
    assert len(starts) == 5 and all(e["time"] == 0 for e in starts)
    assert result["remaining_lots_at_end"] == 1
