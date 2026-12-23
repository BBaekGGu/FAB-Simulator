"""V1 adapter for the archived V2 replay interface."""
import json
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parents[1] / "Simulation_Engine" / "v1_replay.html"


def add_database_history(trace, connection):
    """Attach exact state intervals and lot timestamps from this trace's run."""
    run_id = trace["run_id"]
    states = {}
    rows = connection.execute(
        "SELECT eqp_id,start,end,state FROM equipment_states WHERE run_id=? "
        "ORDER BY eqp_id,start,end", (run_id,))
    for equipment, start, end, state in rows:
        states.setdefault(equipment, []).append([start, end, state])
    lots = [list(row) for row in connection.execute(
        "SELECT release,completed FROM lots WHERE run_id=? ORDER BY release,lot_id",
        (run_id,))]
    trace["states"], trace["lots"] = states, lots
    return trace


def replay_data(trace, live=False):
    if "states" not in trace or "lots" not in trace:
        raise ValueError("Replay requires exact equipment state and lot history")
    geometry = trace.get("geometry", {"width": 500, "height": 240})
    return {"run_id": trace.get("run_id", ""), "duration": trace["time"],
            "time": trace["time"], "width": geometry["width"], "height": geometry["height"],
            "policy": trace.get("policy", ""), "equipment": trace["equipment"],
            "states": trace["states"], "lots": trace["lots"], "live": live,
            "released": trace.get("released", 0), "completed": trace.get("completed", 0),
            "history_truncated": trace.get("partial_display", False)}


def render_replay(trace, live=False):
    payload = json.dumps(replay_data(trace, live), ensure_ascii=False,
                         separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")
    return TEMPLATE.read_text(encoding="utf-8").replace("__REPLAY_DATA__", payload)
