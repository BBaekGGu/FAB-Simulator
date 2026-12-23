"""Compare archived refactor baselines with their matching post-refactor runs.

The run ID and absolute output directory intentionally change. Configuration
metadata is excluded because its schema and output paths changed, while the
run's KPI, daily CSV files and event DB contents are compared exactly.
"""
import csv
import json
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "outputs" / "refactor_regression"
CASES = ("v1_fail_on_10d", "v1_fail_off_10d", "v1_event_db_2d", "v2_oht_5d",
         "v1_edd_3d", "v1_spt_3d", "v1_sptssu_failure_30d")


def first_difference(a, b, path="$"):
    if type(a) is not type(b):
        return f"{path}: {a!r} != {b!r}"
    if isinstance(a, dict):
        for key in sorted(a.keys() | b.keys()):
            if key not in a or key not in b:
                return f"{path}.{key}: missing key"
            issue = first_difference(a[key], b[key], f"{path}.{key}")
            if issue:
                return issue
    elif isinstance(a, (list, tuple)):
        if len(a) != len(b):
            return f"{path}: length {len(a)} != {len(b)}"
        for i, (left, right) in enumerate(zip(a, b)):
            issue = first_difference(left, right, f"{path}[{i}]")
            if issue:
                return issue
    elif a != b:
        return f"{path}: {a!r} != {b!r}"
    return None


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def compare_case(case):
    roots = [ROOT / side / case for side in ("before", "after")]
    runs = [list(root.rglob("seed_042")) for root in roots]
    if any(len(x) != 1 for x in runs):
        raise RuntimeError(f"{case}: expected exactly one seed_042 run per side")
    a, b = (x[0] for x in runs)
    files_a = {p.name: p for p in a.glob("*.csv")}
    files_b = {p.name: p for p in b.glob("*.csv")}
    issues = []
    for name in sorted(files_a.keys() | files_b.keys()):
        if name not in files_a or name not in files_b:
            issues.append(f"{name}: missing")
            continue
        diff = first_difference(rows(files_a[name]), rows(files_b[name]), name)
        if diff:
            issues.append(diff)
    for name in ("run_info.json", "kpi.json"):
        paths = [a / name, b / name]
        if any(p.exists() for p in paths):
            if not all(p.exists() for p in paths):
                issues.append(f"{name}: missing")
                continue
            values = [json.loads(p.read_text(encoding="utf-8-sig")) for p in paths]
            for value in values:
                for key in ("run_id", "output_directory"):
                    value.pop(key, None)
            diff = first_difference(*values, path=name)
            if diff:
                issues.append(diff)
    db_counts = {}
    dbs = [list(root.rglob("simulation.sqlite")) for root in roots]
    if any(dbs):
        if any(len(x) != 1 for x in dbs):
            issues.append("simulation.sqlite: missing or ambiguous")
        else:
            with sqlite3.connect(dbs[0][0]) as left, sqlite3.connect(dbs[1][0]) as right:
                for table in ("events", "equipment_states", "equipment", "lots"):
                    columns = [r[1] for r in left.execute(f"PRAGMA table_info({table})")
                               if r[1] not in {"id", "run_id"}]
                    sql = f"SELECT {','.join(columns)} FROM {table} ORDER BY rowid"
                    left_rows, right_rows = left.execute(sql).fetchall(), right.execute(sql).fetchall()
                    db_counts[table] = [len(left_rows), len(right_rows)]
                    diff = first_difference(left_rows, right_rows, f"database.{table}")
                    if diff:
                        issues.append(diff)
    return {"case": case, "csv_files": len(files_a), "database_row_counts": db_counts,
            "match": not issues, "differences": issues}


def main():
    results = [compare_case(case) for case in CASES]
    target = ROOT / "comparison.json"
    target.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return int(any(not r["match"] for r in results))


if __name__ == "__main__":
    raise SystemExit(main())
