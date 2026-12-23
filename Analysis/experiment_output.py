"""Readable, non-overwriting experiment folders and incremental KPI records."""
import csv
from dataclasses import asdict
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import statistics


KPI_METRICS = (
    "released_lots", "completed_lots", "throughput_lots_per_day", "throughput_wafers",
    "remaining_lots_at_end", "mean_tat_seconds", "p95_tat_seconds", "mean_tardiness_seconds",
    "average_wip_lots", "breakdown_due_count", "breakdown_started_count",
    "breakdown_equipment_seconds", "pm_started_count", "pm_equipment_seconds",
    "cqt_checks", "cqt_violations", "cqt_violation_rate", "cqt_pending_at_observation_end",
    "cqt_completed_excess_seconds", "cqt_pending_overdue_at_observation_end",
    "cqt_pending_overdue_seconds_at_observation_end", "processing_utilization", "total_cost_units",
    "solve_wall_seconds", "elapsed_wall_seconds",
    "cohort_released_lots", "cohort_completed_lots", "cohort_unfinished_lots",
    "cohort_makespan_seconds", "cohort_mean_tat_seconds", "cohort_p95_tat_seconds",
    "cohort_cqt_checks", "cohort_cqt_violations", "cohort_cqt_violation_rate",
    "cohort_cqt_excess_seconds", "cohort_cqt_pending_at_end",
)
RUN_FIELDS = ("policy", "seed", "run_id", "run_status", "error", "output_directory", "cohort_all_lots_completed",
              *KPI_METRICS)


def create_experiment(root, label):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    for n in range(1, 10000):
        path = root / f"{label}_{stamp}_{n:02d}"
        try:
            path.mkdir()
            return path
        except FileExistsError:
            continue
    raise FileExistsError("Could not allocate a unique experiment directory")


def write_metadata(folder, config, policies, seeds, kind):
    dataset = Path(config.excel_path)
    digest = hashlib.sha256()
    with dataset.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    metadata = {
        "kind": kind, "created_local": datetime.now().astimezone().isoformat(),
        "dataset_path": str(dataset.resolve()), "dataset_sha256": digest.hexdigest(),
        "policies": list(policies), "seeds": list(seeds), "base_config": asdict(config),
        "randomness_note": "Equal seeds do not ensure identical draws across policies.",
        "summary_note": "Observation-window metrics include complete and drain_limit_reached runs that reached the observation horizon; full-cohort metrics require all lots completed. Per-metric n excludes missing values. Sample standard deviation requires n >= 2.",
    }
    (Path(folder) / "experiment_config.json").write_text(
        json.dumps(metadata, indent=2, ensure_ascii=False, default=str, allow_nan=False), encoding="utf-8")


def make_row(policy, seed, result, elapsed):
    stats = result.get("dispatch_summary", result.get("stage1_planning", {}))
    row = {"policy": policy, "seed": seed, "run_id": result.get("run_id"),
           "run_status": result.get("run_status"), "error": "",
           "output_directory": result.get("output_directory"), "elapsed_wall_seconds": elapsed}
    row.update({key: result.get(key) for key in KPI_METRICS if key != "elapsed_wall_seconds"})
    row["solve_wall_seconds"] = stats.get("solve_wall_seconds")
    cohort = result.get("full_cohort", {})
    complete = cohort.get("all_lots_completed", False)
    row["cohort_all_lots_completed"] = complete
    for field in ("released_lots", "completed_lots", "unfinished_lots", "makespan_seconds", "mean_tat_seconds", "p95_tat_seconds"):
        row["cohort_" + field] = cohort.get(field)
    row["cohort_cqt_pending_at_end"] = cohort.get("cqt_pending_at_simulation_end")
    for field, source in (("checks", "cqt_checks_observed"), ("violations", "cqt_violations_observed"),
                          ("violation_rate", "cqt_violation_rate_observed"), ("excess_seconds", "cqt_excess_seconds_observed")):
        row["cohort_cqt_" + field] = cohort.get(source) if complete else None
    return row


def write_results(folder, rows, policies):
    """Refresh raw and summary CSVs after each run; missing KPI values are not zero."""
    folder = Path(folder)
    with (folder / "runs.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=RUN_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    fields = ["policy", "n_attempted", "n_complete", "n_other", "n_observation_valid", "n_cohort_complete"]
    for metric in KPI_METRICS:
        fields.extend((metric + "_n", metric + "_mean", metric + "_std"))
    with (folder / "summary.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for policy in policies:
            group = [r for r in rows if r["policy"] == policy]
            ok = [r for r in group if r.get("run_status") == "complete"]
            observed = [r for r in group if r.get("run_status") in ("complete", "drain_limit_reached")]
            cohorts = [r for r in observed if r.get("cohort_all_lots_completed") is True]
            summary = {"policy": policy, "n_attempted": len(group), "n_complete": len(ok),
                       "n_other": len(group) - len(ok), "n_observation_valid": len(observed),
                       "n_cohort_complete": len(cohorts)}
            for metric in KPI_METRICS:
                candidates = cohorts if metric.startswith("cohort_") else observed
                vals = [r[metric] for r in candidates if isinstance(r.get(metric), (int, float))
                        and math.isfinite(r[metric])]
                summary[metric + "_n"] = len(vals)
                summary[metric + "_mean"] = statistics.mean(vals) if vals else None
                summary[metric + "_std"] = statistics.stdev(vals) if len(vals) > 1 else None
            writer.writerow(summary)
