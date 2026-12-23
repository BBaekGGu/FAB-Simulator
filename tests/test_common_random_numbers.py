"""Common random numbers: the same seed gives the same failures, repairs,
sampling decisions and V1 transport times regardless of the dispatching policy."""
import csv
from pathlib import Path

from Data.config import SimConfig
from Data.data_loader import MaintenanceSpec
from FAB_Model.equipment import ToolGroup
from FAB_Model.route import Route, RouteStep
from Simulation_Engine.sim_env import FabSimulation
from test_simulator import model, release, run


def _data():
    groups = [ToolGroup("A", "A", 2), ToolGroup("B", "A", 2)]
    short = [RouteStep(1, "A", mean=2), RouteStep(2, "B", mean=3, sampling_probability=50),
             RouteStep(3, "A", mean=1), RouteStep(4, "B", mean=2, sampling_probability=50)]
    long = [RouteStep(1, "A", mean=9), RouteStep(2, "B", mean=7, sampling_probability=50),
            RouteStep(3, "A", mean=8), RouteStep(4, "B", mean=6, sampling_probability=50)]
    specs = [release(count=4, route="R", product="P", start=0),
             release(count=4, route="R2", product="Q", start=0, priority=1),
             release(count=4, route="R", product="P", start=20),
             release(count=4, route="R2", product="Q", start=25, priority=1)]
    data = model(short, groups, specs)
    data.routes["R2"] = Route("R2", long)
    data.transport = {("Fab", "Fab"): ("uniform", 3, 2)}
    data.breakdown = [MaintenanceSpec(f"F_{g}", "toolgroup", g, False, 15, 10, "exponential", 2,
                                      first_distribution="exponential", interval_distribution="exponential")
                      for g in ("A", "B")]
    # Counter-based PM timing depends on the policy (processed wafers), so it can
    # delay repairs and would reorder draws from a single shared failure stream.
    data.pm = [MaintenanceSpec(f"C_{g}", "toolgroup", g, True, 3, 2, "constant", 4) for g in ("A", "B")]
    return data


def _realisation(tmp_path, policy):
    _, events, _, _ = run(tmp_path / policy, _data(), duration=200, model_version="v1",
                          policy=policy, enable_breakdown=True, seed=7)
    # Per equipment: sampled up-times (previous repair end -> next failure due)
    # and sampled repair durations. Absolute failure times may still shift when a
    # failure waits behind a policy-dependent PM, because the clock restarts after repair.
    uptimes, repairs, last_end, started = {}, {}, {}, {}
    for e in events:
        eq = e["eqp_id"]
        if e["event"] == "BREAKDOWN_DUE":
            uptimes.setdefault(eq, []).append(round(e["time"] - last_end.get(eq, 0), 9))
        elif e["event"] == "BREAKDOWN_START":
            started[eq] = e["time"]
        elif e["event"] == "BREAKDOWN_END":
            repairs.setdefault(eq, []).append(round(e["time"] - started.pop(eq), 9))
            last_end[eq] = e["time"]
    pm_times = [(e["eqp_id"], e["time"]) for e in events if e["event"] == "PM_START"]
    skips, transfers = {}, {}
    for e in events:
        if e["event"] == "STEP_SKIP":
            skips.setdefault(e["lot_id"], []).append(e["step"])
        elif e["event"] == "TRANSFER_END":
            transfers.setdefault(e["lot_id"], []).append(round(e["value"], 9))
    order = [e["lot_id"] for e in events if e["event"] == "STEP_IN"]
    n = min(len(v) for v in uptimes.values())
    uptimes = {k: v[:n] for k, v in uptimes.items()}
    m = min(len(v) for v in repairs.values())
    repairs = {k: v[:m] for k, v in repairs.items()}
    return uptimes, repairs, skips, transfers, order, pm_times


def test_failures_sampling_and_transport_do_not_depend_on_policy(tmp_path):
    fifo = _realisation(tmp_path, "fifo")
    spt = _realisation(tmp_path, "spt")
    # The policies must actually behave differently for the check to mean anything.
    assert fifo[4] != spt[4]
    assert fifo[5] != spt[5]  # counter PM timing differs between the policies
    assert fifo[0] and fifo[2] and fifo[3]
    names = ("failure up-times", "repair durations", "sampling skips", "per-lot transfer times")
    for name, a, b in zip(names, fifo[:4], spt[:4]):
        assert a == b, name


def test_different_seeds_give_different_failures(tmp_path):
    def breakdowns(seed):
        _, events, _, _ = run(tmp_path / str(seed), _data(), duration=200, model_version="v1",
                              policy="fifo", enable_breakdown=True, seed=seed)
        return [(e["eqp_id"], e["time"]) for e in events if e["event"] == "BREAKDOWN_DUE"]
    assert breakdowns(7) != breakdowns(8)


def test_v1_diagnostics_write_lot_records_and_open_cqt(tmp_path):
    groups = [ToolGroup("D", "D", 400, location="Delay"), ToolGroup("G", "A", 1)]
    data = model([RouteStep(1, "G", mean=2, cqt_target=3, cqt_limit=1),
                  RouteStep(2, "D", mean=4),
                  RouteStep(3, "G", mean=2)], groups, [release(count=3)])
    data.transport = {("Fab", "Fab"): ("constant", 5, 0)}
    config = SimConfig(model_version="v1", duration=86400 + 1, output_dir=tmp_path, policy="fifo",
                       enable_breakdown=False, warmup_diagnostics=True, run_output_dir=tmp_path / "run")
    FabSimulation(config, data).run()
    with (tmp_path / "run" / "lots.csv").open(encoding="utf-8-sig") as f:
        lots = {r["lot_id"]: r for r in csv.DictReader(f)}
    assert set(lots) == {"L00000001", "L00000002", "L00000003"}
    first = lots["L00000001"]
    assert first["status"] == "complete"
    # Release -> G (2) -> delay (4) -> transfer (5) -> G (2): TAT 13, CQT elapsed 9 > 1.
    assert float(first["tat_seconds"]) == 13
    assert float(first["processing_seconds"]) == 4
    assert float(first["delay_seconds"]) == 4
    assert float(first["transfer_seconds"]) == 5
    assert int(first["cqt_checks"]) == 1 and int(first["cqt_violations"]) == 1
    assert float(first["cqt_excess_seconds"]) == 8
    total = sum(float(first[k]) for k in ("transfer_seconds", "queue_seconds", "assigned_to_process_start_seconds",
                                          "processing_seconds", "process_end_to_step_out_seconds", "delay_seconds"))
    assert total == float(first["tat_seconds"])
    with (tmp_path / "run" / "daily.csv").open(encoding="utf-8-sig") as f:
        day = next(csv.DictReader(f))
    for column in ("active_cqt_timers_end", "overdue_cqt_timers_end", "route_index_mean_fraction_end",
                   "route_index_0_10_pct_lots_end"):
        assert column in day
