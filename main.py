"""Command-line entry point. All internal durations are seconds."""
import argparse
import json
import time
from pathlib import Path
from Analysis.experiment_output import create_experiment, make_row, write_metadata, write_results
from Data.config import SimConfig
from Data.model_config import make_model_config
from Data.data_loader import DataLoader
from FAB_Model.dispatch_policy import POLICIES
from Simulation_Engine.sim_env import FabSimulation


def main():
    parser = argparse.ArgumentParser(description="SMT 2020 LVHM FAB simulator (salabim)")
    parser.add_argument("--data", type=Path, default=SimConfig().excel_path)
    parser.add_argument("--days", type=float, default=180,
                        help="release and KPI observation period in days, including warm-up (default: 180 = 90 warm-up + 90 test)")
    parser.add_argument("--warmup-days", type=float, default=None,
                        help="discard this initial period from KPI observation (default: half of --days)")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--v1", action="store_true", help="V1: dataset-distribution transport (default)")
    parser.add_argument("--policy", choices=tuple(POLICIES), default="edd")
    parser.add_argument("--live-gantt", action="store_true", help="open local live layout and machine Gantt (V1 without breakdowns)")
    parser.add_argument("--live-port", type=int, default=8765)
    parser.add_argument("--live-speed", type=float, default=3600, help="simulated seconds per real second for live Gantt")
    parser.add_argument("--animate", action="store_true")
    parser.add_argument("--animation-speed", type=float, default=3600, help="simulation seconds per real second")
    parser.add_argument("--video", choices=("gif",), help="save a GIF in the run output folder (also works without --animate)")
    parser.add_argument("--video-fps", type=float, default=5, help="recorded GIF frames per second")
    parser.add_argument("--drain-limit-days", type=float, default=365, help="maximum extra days to finish released lots")
    drain = parser.add_mutually_exclusive_group()
    drain.add_argument("--drain", action="store_true",
                       help="after the observation horizon, keep running until released lots finish (up to --drain-limit-days)")
    drain.add_argument("--no-drain", action="store_true", help="stop at the observation horizon (default; kept for compatibility)")
    parser.add_argument("--progress", action="store_true", help="Print daily simulation progress to stderr")
    parser.add_argument("--max-lots", type=int)
    parser.add_argument("--no-breakdown", action="store_true")
    parser.add_argument("--output", type=Path, default=Path("outputs"), help="parent directory for a new experiment")
    parser.add_argument("--validate-only", action="store_true")
    args = parser.parse_args()
    if args.live_gantt and not args.no_breakdown:
        parser.error("--live-gantt requires V1 with --no-breakdown")
    warmup_days = args.days / 2 if args.warmup_days is None else args.warmup_days
    if not 0 <= warmup_days < args.days:
        parser.error("--warmup-days must be non-negative and shorter than --days")
    config = make_model_config("v1", policy=args.policy, enable_breakdown=not args.no_breakdown,
        excel_path=args.data, duration=args.days * 86400, warmup=warmup_days * 86400, seed=args.seed,
        animate=args.animate or bool(args.video),
        animation_blind=bool(args.video) and not args.animate, animation_speed=args.animation_speed,
        video_format=args.video, video_fps=args.video_fps, drain=args.drain,
        drain_limit=args.drain_limit_days * 86400,
        progress=args.progress,
        live_gantt=args.live_gantt,
        live_port=args.live_port, live_speed=args.live_speed,
        max_lots=args.max_lots, output_dir=args.output)
    if args.validate_only:
        d = DataLoader(config.excel_path, config.release_mode).load()
        result = {"source": d.source, "routes": {k: len(v.steps) for k, v in d.routes.items()},
                  "toolgroups": len(d.groups), "physical_equipment": sum(g.count for g in d.groups.values() if not g.virtual),
                  "virtual_equipment_nominal": sum(g.count for g in d.groups.values() if g.virtual),
                  "release_rows": len(d.releases), "pm_schedules": len(d.pm), "breakdown_schedules": len(d.breakdown)}
    else:
        policy = config.policy
        experiment = create_experiment(args.output, config.model_version)
        config.output_dir = experiment
        config.run_output_dir = experiment / "runs" / policy / f"seed_{config.seed:03d}"
        write_metadata(experiment, config, [policy], [config.seed], "single_run")
        write_results(experiment, [], [policy])
        started = time.perf_counter()
        try:
            result = FabSimulation(config).run()
        except Exception as exc:
            write_results(experiment, [{"policy": policy, "seed": config.seed, "run_status": "failed",
                                       "error": f"{type(exc).__name__}: {exc}",
                                       "output_directory": str(config.run_output_dir.resolve()),
                                       "elapsed_wall_seconds": time.perf_counter() - started}], [policy])
            raise
        write_results(experiment, [make_row(policy, config.seed, result, time.perf_counter() - started)], [policy])
        result["experiment_directory"] = str(experiment.resolve())
    print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
