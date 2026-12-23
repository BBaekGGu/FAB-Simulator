"""Render a new V1 viewer from an existing detailed trace, without modifying it."""
import argparse
import csv
import json
import sqlite3
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from Analysis.v1_replay import add_database_history, render_replay


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path, help="existing gantt_trace.json")
    parser.add_argument("--output", type=Path, help="new HTML (default: gantt_v1.html beside trace)")
    args = parser.parse_args()
    output = args.output or args.trace.with_name("gantt_v1.html")
    if output.exists():
        parser.error(f"refusing to overwrite existing file: {output}")
    data = json.loads(args.trace.read_text(encoding="utf-8"))
    layout = args.trace.with_name("layout.csv")
    if layout.exists():
        with layout.open(encoding="utf-8-sig", newline="") as stream:
            geometry = {row["EQP_ID"]: row for row in csv.DictReader(stream)}
        for eq in data.get("equipment", []):
            row = geometry.get(eq["id"])
            if row:
                eq["width"], eq["height"] = float(row["WIDTH"]), float(row["HEIGHT"])
                eq["bay"] = int(row["BAY"])
    # Older traces have no extents; the V1 synthetic layout used 500 × 240 m.
    data.setdefault("geometry", {"width": 500, "height": 240})
    if "states" not in data or "lots" not in data:
        database = next((p / "simulation.sqlite" for p in args.trace.parents
                         if (p / "simulation.sqlite").is_file()), None)
        if database is None:
            parser.error("old trace lacks state history and no simulation.sqlite was found")
        with sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True) as connection:
            add_database_history(data, connection)
    output.write_text(render_replay(data), encoding="utf-8")
    print(output.resolve())


if __name__ == "__main__":
    main()
