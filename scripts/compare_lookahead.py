"""Compare finished warm-up diagnostics runs for one CQT target group. Reads files only."""
import argparse
import json
from pathlib import Path

import pandas as pd


def summarize(folder, target, start_day):
    info = json.loads((folder / "run_info.json").read_text(encoding="utf-8"))
    look = info.get("lookahead")
    name = info["policy"] + ("" if not look else " + B(wait)" if look["waiting_allowed"] else " + B(no wait)")
    read = lambda f: pd.read_csv(folder / f, encoding="utf-8-sig")
    daily, pairs, lots = read("daily.csv"), read("cqt_pairs_daily.csv"), read("lots.csv")
    daily, pairs = daily[daily.day_start >= start_day], pairs[pairs.day_start >= start_day]
    if daily.empty:
        raise SystemExit(f"{folder}: no data on or after day {start_day:g}")
    done = lots[(lots.status == "complete") & (lots.completion_seconds >= start_day * 86400)]
    into, out = pairs[pairs.target_toolgroup == target], pairs[pairs.source_toolgroup == target]
    released = daily.released_lots.sum()
    rate = lambda p: 100 * p.cqt_violations.sum() / p.cqt_checks.sum() if p.cqt_checks.sum() else float("nan")
    row = {"run": name, "seed": info["seed"], "days": f"{start_day:g}-{daily.day_end.max():g}",
           "target checks": into.cqt_checks.sum(), "target violations": into.cqt_violations.sum(),
           "target violation %": rate(into),
           "target overdue at end": into[into.day_end == daily.day_end.max()].overdue_timers_end.sum(),
           "next CQT violation %": rate(out), "FAB violations per released lot": daily.cqt_violations.sum() / released,
           "completed lots": daily.completed_lots.sum(), "mean TAT (days)": done.tat_seconds.mean() / 86400,
           "late lots %": 100 * (done.tardiness_seconds > 0).mean(), "WIP at end": daily.wip_end_lots.iloc[-1]}
    if look and target in look["groups"]:
        holds = read("lookahead_daily.csv")
        holds = holds[(holds.toolgroup == target) & (holds.day_start >= start_day)]
        row.update({"holds": holds.holds.sum(), "held tool-hours": holds.hold_seconds.sum() / 3600,
                    "expired holds": holds.end_expired.sum()})
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folders", nargs="+", type=Path, help="experiment folders (outputs/warmup_v1_...)")
    parser.add_argument("--target", default="Dielectric_BE_28")
    parser.add_argument("--start-day", type=float, default=90)
    args = parser.parse_args()
    runs = [path.parent for folder in args.folders for path in sorted(folder.glob("runs/*/seed_*/run_info.json"))]
    if not runs:
        parser.error("no finished runs found")
    table = pd.DataFrame([summarize(run, args.target, args.start_day) for run in runs])
    table.index = [f"[{i + 1}]" for i in range(len(table))]
    print(table.T.to_string(float_format=lambda v: f"{v:.2f}"))


if __name__ == "__main__":
    main()
