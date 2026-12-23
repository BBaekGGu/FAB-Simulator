"""Run V1 with compact daily aggregates to investigate warm-up."""
import argparse
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from Analysis.experiment_output import create_experiment
from Data.config import SimConfig
from Data.model_config import make_model_config
from Data.data_loader import DataLoader
from FAB_Model.dispatch_policy import POLICIES
from Simulation_Engine.sim_env import FabSimulation


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=SimConfig().excel_path)
    parser.add_argument("--days", type=float, default=10)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--replications", type=int, default=1)
    parser.add_argument("--policy", "--policies", dest="policies", nargs="+", choices=tuple(POLICIES), default=("edd", "spt"))
    parser.add_argument("--v1", action="store_true", help="V1 dataset-distributed transport (default)")
    parser.add_argument("--no-breakdown", action="store_true", help="disable stochastic failures")
    parser.add_argument("--output", type=Path, default=Path("outputs"))
    parser.add_argument("--progress", action="store_true")
    defaults = SimConfig()
    parser.add_argument("--lookahead-groups", nargs="+", default=(), metavar="TOOLGROUP",
                        help="use method B for these table tool groups; others keep --policies")
    parser.add_argument("--no-wait", action="store_true", help="method B without holding a tool for an expected lot")
    parser.add_argument("--cqt-weight", type=float, default=defaults.lookahead_cqt_weight)
    parser.add_argument("--tardiness-weight", type=float, default=defaults.lookahead_tardiness_weight)
    parser.add_argument("--waiting-weight", type=float, default=defaults.lookahead_waiting_weight)
    args = parser.parse_args()
    if args.replications < 1 or len(set(args.policies)) != len(args.policies):
        parser.error("replications must be positive and policies unique")
    if args.no_wait and not args.lookahead_groups:
        parser.error("--no-wait requires --lookahead-groups")
    cfg = make_model_config("v1", policy=args.policies[0],
                    enable_breakdown=not args.no_breakdown, excel_path=args.data,
                    duration=args.days * 86400, warmup=0,
                    seed=args.seed, warmup_diagnostics=True, progress=args.progress,
                    lookahead_groups=tuple(args.lookahead_groups), lookahead_wait=not args.no_wait,
                    lookahead_cqt_weight=args.cqt_weight, lookahead_tardiness_weight=args.tardiness_weight,
                    lookahead_waiting_weight=args.waiting_weight)
    data = DataLoader(args.data, cfg.release_mode).load()
    folder = create_experiment(args.output, "warmup_" + cfg.model_version)
    cfg.output_dir = folder
    seeds = list(range(args.seed, args.seed + args.replications))
    digest = hashlib.sha256()
    with args.data.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    metadata = {"kind": "warmup_diagnostics", "dataset_path": str(args.data.resolve()),
                "dataset_sha256": digest.hexdigest(), "policies": args.policies,
                "seeds": seeds, "config": asdict(cfg),
                "note": ("Daily summaries, not proof of steady state. Equal seeds give common random numbers for "
                         "failures/repairs (per equipment and schedule) and sampling/V1 transport (per lot); "
                         "released lot IDs follow the fixed release calendar.")}
    (folder / "experiment_config.json").write_text(json.dumps(metadata, default=str, ensure_ascii=False, indent=2), encoding="utf-8")
    failures = []
    for policy in args.policies:
        for seed in seeds:
            cfg.policy, cfg.seed = policy, seed
            cfg.run_output_dir = folder / "runs" / policy / f"seed_{seed:03d}"
            print(f"Running warm-up diagnostics: policy={policy} seed={seed}", file=sys.stderr, flush=True)
            t = time.perf_counter()
            try:
                result = FabSimulation(cfg, data=data).run()
                print(f"Completed {policy} seed={seed} in {time.perf_counter()-t:.1f} s: {result['output_directory']}", flush=True)
            except Exception as exc:
                failures.append(f"{policy} seed={seed}: {type(exc).__name__}: {exc}")
                print(failures[-1], file=sys.stderr, flush=True)
    print(json.dumps({"experiment_directory": str(folder.resolve()), "failures": failures}, ensure_ascii=False, indent=2))
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
