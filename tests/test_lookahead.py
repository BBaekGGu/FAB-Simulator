"""T1-T11: small timetables for rule-based look-ahead dispatching (method B)."""
import csv
import random
from datetime import timedelta

import pytest

from Data.config import SimConfig
from Data.data_loader import MaintenanceSpec, ReleaseSpec
from FAB_Model.equipment import ToolGroup
from FAB_Model.lookahead import expected_remaining
from FAB_Model.route import Route, RouteStep
from Simulation_Engine.sim_env import FabSimulation
from test_simulator import EPOCH, model, run
from test_maintenance import failure, fixed_pm

MIN = 60.0


def spec(route, start=0, due=1440):
    return ReleaseSpec("P" + route, route, "regular", 10, False, 1, EPOCH + timedelta(minutes=start),
                       EPOCH + timedelta(minutes=start + due), count=1)


def fab(tools=1, transport=("constant", 5 * MIN, 0), c_processing=15, limit=30, sources=1, extra=()):
    """A (60 min) and B (50 min) wait at M; C arrives at 20 and must start by 45.

    C is released first so its upstream job is already observable at time 0.
    """
    groups = [ToolGroup("S", "S", sources), ToolGroup("M", "M", tools), ToolGroup("Z", "Z", 1)]
    data = model([RouteStep(1, "Z")], groups, [spec("C"), spec("A"), spec("B"), *extra])
    data.routes.clear()
    data.routes.update({
        "A": Route("A", [RouteStep(1, "M", mean=60 * MIN)]),
        "B": Route("B", [RouteStep(1, "M", mean=50 * MIN)]),
        "C": Route("C", [RouteStep(1, "S", mean=c_processing * MIN, cqt_target=2, cqt_limit=limit * MIN),
                         RouteStep(2, "M", mean=40 * MIN)])})
    data.transport = {("Fab", "Fab"): transport}
    return data


def look(tmp_path, data, duration=400, **options):
    options = {"lookahead_groups": ("M",), "enable_breakdown": True, "policy": "edd", **options}
    _, events, _, _ = run(tmp_path, data, duration=duration * MIN, **options)
    return events


def starts(events, tool="M"):
    letters = {"L00000001": "C", "L00000002": "A", "L00000003": "B"}
    return [(letters.get(e["lot_id"], e["lot_id"]), round(e["time"] / MIN, 3)) for e in events
            if e["event"] == "STEP_IN" and (e["eqp_id"] or "").startswith(tool)]


def holds(events, name="HOLD_START"):
    return [(e["eqp_id"], round(e["time"] / MIN, 3)) for e in events if e["event"] == name]


def reasons(events):
    import json
    return [json.loads(e["detail"])["reason"] for e in events if e["event"] == "HOLD_END"]


def strip(events):
    return [(e["time"], e["event"], e["lot_id"], e["eqp_id"], e["step"], e["value"]) for e in events]


def test_t01_off_uses_the_original_selector(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("look-ahead must not run when it is off")
    monkeypatch.setattr("FAB_Model.lookahead.LookaheadController.dispatch", forbidden)
    events = look(tmp_path, fab(), lookahead_groups=())
    assert starts(events) == [("A", 0), ("B", 60), ("C", 110)]
    assert not holds(events)


def test_t02_holds_the_tool_for_an_urgent_expected_lot(tmp_path):
    events = look(tmp_path, fab())
    assert holds(events) == [("M_001", 0)]
    assert starts(events)[0] == ("C", 20)
    assert reasons(events) == ["reserved_lot_started"]
    assert not [e for e in events if e["event"] == "CQT_VIOLATION"]


def test_t03_starts_immediately_when_cqt_has_no_weight(tmp_path):
    events = look(tmp_path, fab(), lookahead_cqt_weight=0)
    assert starts(events)[0][1] == 0 and not holds(events)


def test_t04_waiting_disabled_never_holds(tmp_path):
    events = look(tmp_path, fab(), lookahead_wait=False)
    assert starts(events)[0][1] == 0 and not holds(events)


def test_t05_late_lot_expires_the_hold_and_another_lot_starts(tmp_path, monkeypatch):
    # The estimate stays at 5 minutes while the realised transfer takes 40.
    from Transport.v1 import DistributionTransport
    monkeypatch.setattr(DistributionTransport, "time_to_group", lambda self, origin, group, rng=None: 40 * MIN)
    events = look(tmp_path, fab())
    assert reasons(events)[0] == "expired"
    # Expected at 20, grace 5: released at 25 and not held for the same lot again.
    assert holds(events, "HOLD_END") == [("M_001", 25)] and len(holds(events)) == 1
    assert starts(events)[0][1] == 25 and starts(events)[0][0] in "AB"


def test_t06_tool_failure_cancels_the_hold_and_redecides_after_repair(tmp_path):
    data = fab()
    data.breakdown = [failure("M", 10 * MIN, 30 * MIN, interval=1e6)]
    events = look(tmp_path, data)
    assert reasons(events)[0] == "tool_down"
    assert holds(events, "HOLD_END")[0] == ("M_001", 10)
    # C arrived at 20 during the repair and can still meet its deadline of 45.
    assert starts(events)[0] == ("C", 40)


def test_t06b_upstream_failure_updates_the_expected_arrival(tmp_path):
    data = fab()
    data.breakdown = [failure("S", 10 * MIN, 120 * MIN, interval=1e6)]
    events = look(tmp_path, data)
    assert holds(events, "HOLD_END")[0] == ("M_001", 10)
    assert starts(events)[0][1] == 10


@pytest.mark.parametrize("breakdowns", [True, False])
def test_t07_calendar_pm_is_not_delayed_by_a_hold(tmp_path, breakdowns):
    data = fab()
    data.pm = [fixed_pm("M", 10 * MIN, 5 * MIN, interval=1e6)]
    events = look(tmp_path, data, enable_breakdown=breakdowns)
    pm = [e["time"] / MIN for e in events if e["event"] == "PM_START"]
    assert pm == [10]
    assert starts(events)[0] == ("C", 20)


def test_t07_pm_due_during_a_hold_starts_on_time(tmp_path, monkeypatch):
    # The PM check normally prevents such a hold; bypass it to force the overlap.
    monkeypatch.setattr("FAB_Model.scheduling.FixedPMCalendar.next_slot", lambda self, start, duration: start)
    data = fab()
    data.pm = [fixed_pm("M", 10 * MIN, 5 * MIN, interval=1e6)]
    events = look(tmp_path, data)
    assert holds(events)[0] == ("M_001", 0)
    assert holds(events, "HOLD_END")[0] == ("M_001", 10) and reasons(events)[0] == "tool_down"
    assert [e["time"] / MIN for e in events if e["event"] == "PM_START"] == [10]


def test_t07b_counter_pm_runs_at_once_while_lots_and_an_urgent_arrival_wait(tmp_path):
    data = fab(c_processing=70, extra=[])
    data.pm = [MaintenanceSpec("C_M", "toolgroup", "M", True, 1000, 1, "constant", 5 * MIN)]
    events = look(tmp_path, data)
    end = next(e["time"] for e in events if e["event"] == "PROCESS_END" and e["eqp_id"] == "M_001")
    assert [e["time"] for e in events if e["event"] == "PM_START"] == [end]


def test_t08_only_one_of_three_tools_is_held(tmp_path):
    extra = [spec("A"), spec("B"), spec("A")]
    events = look(tmp_path, fab(tools=3, extra=extra))
    assert len(holds(events)) == 1
    assert sum(time == 0 for _, time in starts(events)) == 2
    assert ("C", 20) in starts(events)


def test_t08b_no_hold_when_another_tool_is_free(tmp_path):
    data = fab(tools=3)
    events = look(tmp_path, data)
    assert not holds(events) and starts(events) == [("A", 0), ("B", 0), ("C", 20)]


def test_t09_hidden_future_does_not_change_current_decisions(tmp_path, monkeypatch):
    original = FabSimulation.substream
    seen, realised = [], []
    for case in range(4):
        monkeypatch.setattr(FabSimulation, "substream", lambda self, kind, *key, case=case:
                            random.Random(f"{case}:{kind}:{key}") if kind in {"down", "transport"}
                            else original(self, kind, *key))
        data = fab(transport=("uniform", 7.5 * MIN, 2.5 * MIN), limit=40)
        data.breakdown = [MaintenanceSpec("F", "toolgroup", g, False, 1e7, 1e7, "exponential", 1e4,
                                          first_distribution="exponential", interval_distribution="exponential")
                          for g in ("S", "M")]
        events = look(tmp_path / str(case), data)
        arrival = next(e["time"] for e in events if e["event"] == "TRANSFER_END")
        realised.append(arrival)
        seen.append([e for e in strip(events) if e[0] < 15 * MIN + 5 * MIN and e[1] in {"HOLD_START", "HOLD_END", "ASSIGNED"}]
                    + [e["detail"] for e in events if e["event"] == "HOLD_START"])
    assert len(set(realised)) == 4  # the futures really differ
    assert seen[0] and all(s == seen[0] for s in seen)


def test_t10_random_draws_match_the_baseline(tmp_path):
    def draws(folder, **options):
        data = fab(tools=2, transport=("uniform", 7.5 * MIN, 2.5 * MIN), sources=2,
                   extra=[spec(r, start) for start in range(10, 400, 25) for r in "ABC"])
        for route in "C":
            data.routes[route].steps.append(RouteStep(3, "Z", mean=MIN, sampling_probability=50))
        data.breakdown = [MaintenanceSpec(f"F_{g}", "toolgroup", g, False, 200 * MIN, 100 * MIN, "exponential", 10 * MIN,
                                          first_distribution="exponential", interval_distribution="exponential")
                          for g in ("S", "M")]
        events = look(folder, data, duration=3000, **options)
        up, repair, last, begun, moves, skips = {}, {}, {}, {}, {}, []
        for e in events:
            eq = e["eqp_id"]
            if e["event"] == "BREAKDOWN_DUE":
                up.setdefault(eq, []).append(round(e["time"] - last.get(eq, 0), 6))
            elif e["event"] == "BREAKDOWN_START":
                begun[eq] = e["time"]
            elif e["event"] == "BREAKDOWN_END":
                repair.setdefault(eq, []).append(round(e["time"] - begun[eq], 6))
                last[eq] = e["time"]
            elif e["event"] == "TRANSFER_END":
                moves.setdefault(e["lot_id"], []).append(round(e["value"], 6))
            elif e["event"] == "STEP_SKIP":
                skips.append(e["lot_id"])
        return up, repair, moves, sorted(skips), starts(events)
    base, b = draws(tmp_path / "edd", lookahead_groups=()), draws(tmp_path / "b")
    assert base[4] != b[4]
    assert base[0] and base[1] and base[2] and base[3]
    assert base[:4] == b[:4]


def test_t11_urgent_stream_does_not_starve_an_ordinary_lot(tmp_path):
    # Urgent work alone exceeds the tool's capacity (one 40-minute lot every 30 minutes).
    data = fab(sources=5, limit=200, extra=[spec("C", start) for start in range(30, 3000, 30)])
    free = look(tmp_path / "free", data, duration=3000, lookahead_max_wait=1e9)
    capped = look(tmp_path / "capped", data, duration=3000, lookahead_max_wait=600 * MIN)
    first = {name: dict(reversed([(e["lot_id"], e["time"] / MIN) for e in events
                                  if e["event"] == "STEP_IN" and e["eqp_id"] == "M_001"]))
             for name, events in {"free": free, "capped": capped}.items()}
    for lot in ("L00000002", "L00000003"):
        assert first["capped"][lot] <= 600 + 3 * 60


def test_unsupported_groups_are_rejected(tmp_path):
    data = fab()
    data.groups["M"].kind = "batch"
    with pytest.raises(ValueError, match="table tool groups only"):
        FabSimulation(SimConfig(output_dir=tmp_path, lookahead_groups=("M",)), data)


def test_daily_record_counts_holds(tmp_path):
    config = SimConfig(duration=86400, output_dir=tmp_path, warmup_diagnostics=True,
                       lookahead_groups=("M",), run_output_dir=tmp_path / "run")
    FabSimulation(config, fab()).run()
    with (tmp_path / "run" / "lookahead_daily.csv").open(encoding="utf-8-sig") as f:
        row = next(csv.DictReader(f))
    assert (row["starts"], row["holds"], row["end_reserved_lot_started"]) == ("3", "1", "1")
    assert float(row["hold_seconds"]) == 20 * MIN


@pytest.mark.parametrize("kind,offset,elapsed,expected", [
    ("exponential", 0, 0, 450), ("exponential", 0, 2000, 450),
    (None, 0, 100, 350), (" Exponential ", 0, 2000, 450), ("constant", 0, 100, 350), ("constant", 0, 500, 0),
    ("uniform", 150, 0, 450), ("uniform", 150, 100, 350), ("uniform", 150, 400, 100), ("uniform", 150, 700, 0),
])
def test_expected_remaining_time_follows_the_distribution(kind, offset, elapsed, expected):
    assert expected_remaining(kind, 450, offset, elapsed) == pytest.approx(expected)


@pytest.mark.parametrize("kind,remaining", [("constant", 20), ("exponential", 30)])
def test_expected_repair_time_follows_the_distribution(tmp_path, kind, remaining):
    data = fab()
    data.breakdown = [MaintenanceSpec("F", "toolgroup", "S", False, 1e7, 10 * MIN, kind, 30 * MIN)]
    sim = FabSimulation(SimConfig(duration=1e5, output_dir=tmp_path, lookahead_groups=("M",)), data)
    sim.env.run(till=10 * MIN + 1e-3)
    tool = sim.equipment["S_001"]
    assert tool.down and tool.maintenance_manager.current is not None
    distribution, mean, started = tool.maintenance_manager.current
    tool.maintenance_manager.current = (distribution, mean, started - 10 * MIN)  # 10 minutes into the repair
    assert sim.lookahead.expected_down(tool) / MIN == pytest.approx(remaining, abs=1e-3)
    sim.db.close()
