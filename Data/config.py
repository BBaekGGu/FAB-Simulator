from dataclasses import dataclass, field
from pathlib import Path
import math
from FAB_Model.dispatch_policy import POLICIES

ROOT = Path(__file__).resolve().parents[1]


@dataclass
class SimConfig:
    excel_path: Path = ROOT / "Data/SMT_2020_Model_Data_-_LVHM.xlsx"
    duration: float = 30 * 86400
    warmup: float = 0.0  # seconds, observation begins here
    seed: int = 42
    animate: bool = False
    animation_blind: bool = False
    video_format: str | None = None  # optional GIF recording
    video_fps: float = 5.0
    drain: bool = False  # fixed observation horizon by default; main.py --drain enables draining
    drain_limit: float = 365 * 86400.0
    progress: bool = False
    model_version: str = "v1"  # sampled transport
    policy: str = "edd"
    # Rule-based look-ahead (method B). Empty groups keep pure immediate dispatching.
    lookahead_groups: tuple[str, ...] = ()
    lookahead_wait: bool = True  # False: compare waiting lots only, never hold a tool
    lookahead_horizon: float = 3600.0  # expected-arrival window and longest hold, seconds
    lookahead_grace: float = 300.0  # hold expiry after the expected arrival, seconds
    lookahead_max_wait: float = 48 * 3600.0  # an older waiting lot is started first
    # Untuned relative costs: one violation equals this many lot-hours of waiting.
    lookahead_cqt_weight: float = 10.0
    lookahead_tardiness_weight: float = 1.0
    lookahead_waiting_weight: float = 1.0
    warmup_diagnostics: bool = False  # aggregate-only warm-up investigation
    live_gantt: bool = False
    live_port: int = 8765
    live_speed: float = 3600.0  # simulated seconds per wall-clock second
    release_mode: str = "variable"
    output_dir: Path = ROOT / "outputs"
    run_output_dir: Path | None = None  # optional human-readable artifact directory
    max_lots: int | None = None
    enable_pm: bool = True
    enable_breakdown: bool = True
    log_buffer_size: int = 5000
    flush_interval: float = 3600
    # Synthetic geometry, not measured dimensions from the thesis.
    fab_width: float = 500
    fab_height: float = 240
    bay_columns: int = 20
    bay_rows: int = 2
    zone_sizes: tuple[int, ...] = (20, 30)  # historical layout output columns
    animation_speed: float = 3600
    # Illustrative cost units, not currency estimates. Calibrate for research.
    costs: dict = field(default_factory=lambda: {
        "processing_hour": 1.0, "setup_hour": 1.0, "pm_hour": 1.0,
        "breakdown_hour": 1.0, "wip_lot_hour": 0.01,
        "transfer": 0.01, "cqt_violation": 1.0, "tardy_lot_hour": 0.1,
    })

    @property
    def interruptible_maintenance(self):
        # Preserve V1's fixed-PM path when failures are disabled.
        return self.enable_breakdown

    def validate(self):
        if self.model_version != "v1":
            raise ValueError("Only V1 is active; V2 is preserved under archive/v2")
        if not self.enable_pm:
            raise ValueError("V1 requires PM")
        if self.interruptible_maintenance and (self.live_gantt or self.animate or self.video_format):
            raise ValueError("Gantt and animation are supported for V1 without failures")
        if self.release_mode != "variable":
            raise ValueError("V1 requires variable-due-date lot releases")
        if self.policy not in POLICIES:
            raise ValueError("Unknown dispatch policy")
        if len(set(self.lookahead_groups)) != len(self.lookahead_groups):
            raise ValueError("Look-ahead tool groups must be unique")
        if any(not math.isfinite(v) or v <= 0 for v in (self.lookahead_horizon, self.lookahead_max_wait)):
            raise ValueError("Look-ahead horizon and maximum wait must be finite and positive")
        if any(not math.isfinite(v) or v < 0 for v in (self.lookahead_grace, self.lookahead_cqt_weight,
                                                       self.lookahead_tardiness_weight, self.lookahead_waiting_weight)):
            raise ValueError("Look-ahead grace and weights must be finite and non-negative")
        if self.warmup_diagnostics and (self.drain or self.animate or self.live_gantt or self.video_format):
            raise ValueError("Warm-up diagnostics requires no drain, animation or live Gantt")
        if not 1 <= self.live_port <= 65535 or not math.isfinite(self.live_speed) or self.live_speed <= 0:
            raise ValueError("Invalid live Gantt port or speed")
        if self.video_format not in (None, "gif"):
            raise ValueError("video_format must be gif or None")
        if self.video_format and not self.animate:
            raise ValueError("video recording requires animation")
        if not math.isfinite(self.video_fps) or self.video_fps <= 0:
            raise ValueError("video_fps must be finite and positive")
        if not math.isfinite(self.drain_limit) or self.drain_limit <= 0:
            raise ValueError("drain_limit must be finite and positive")
        if not math.isfinite(self.animation_speed) or self.animation_speed <= 0:
            raise ValueError("animation_speed must be finite and positive")

        if self.duration <= 0 or self.flush_interval <= 0:
            raise ValueError("duration and flush_interval must be positive")
        if not 0 <= self.warmup < self.duration:
            raise ValueError("warmup must satisfy 0 <= warmup < duration")
        if self.max_lots is not None and self.max_lots <= 0:
            raise ValueError("max_lots must be positive")
        if self.fab_width <= 0 or self.fab_height <= 0:
            raise ValueError("geometry must be positive")
        if self.bay_columns * self.bay_rows != 40:
            raise ValueError("This layout requires 40 intra-bays")
