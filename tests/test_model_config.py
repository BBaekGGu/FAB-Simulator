import pytest
import sys
from types import SimpleNamespace
from Data.model_config import make_model_config


@pytest.mark.parametrize("failures", [True, False])
def test_model_options_keep_pm_and_control_failures(failures):
    cfg = make_model_config("v1", policy="fifo", enable_breakdown=failures)
    assert cfg.model_version == "v1"
    assert cfg.enable_pm and cfg.enable_breakdown is failures
    assert cfg.interruptible_maintenance == failures


def test_variable_release_required_and_old_flags_removed():
    with pytest.raises(ValueError, match="variable-due-date"):
        make_model_config("v1", release_mode="periodic")
    with pytest.raises(TypeError):
        make_model_config("v1", stage1=True)
    with pytest.raises(ValueError, match="Only V1"):
        make_model_config("v2")


def test_new_policy_registration_is_accepted_by_v1(tmp_path, monkeypatch):
    from FAB_Model.dispatch_policy import POLICIES
    from FAB_Model.equipment import ToolGroup
    from FAB_Model.route import RouteStep
    from Simulation_Engine.sim_env import FabSimulation
    from test_simulator import model, release

    monkeypatch.setitem(POLICIES, "test_new_rule", lambda model, lot, eq, wafers: (lot.queue_time, lot.lot_id))
    data = model([RouteStep(1, "A", mean=1)], [ToolGroup("A", "A", 1)], [release(wafers=1)])
    cfg = make_model_config("v1", policy="test_new_rule", duration=20, output_dir=tmp_path)
    assert FabSimulation(cfg, data).run()["total_completed_lots"] == 1


@pytest.mark.parametrize("failures", [True, False])
def test_main_and_diagnostic_entry_points_use_same_model_settings(tmp_path, monkeypatch, failures):
    import main as main_entry
    from scripts import warmup_diagnostics as diagnostic_entry

    seen = []
    def capture(*args, **kwargs):
        cfg = make_model_config(*args, **kwargs)
        seen.append(cfg)
        return cfg
    data = SimpleNamespace(source="test", routes={}, groups={}, releases=[], pm=[], breakdown=[])
    class Loader:
        def __init__(self, *args, **kwargs):
            pass
        def load(self):
            return data
    class Simulation:
        def __init__(self, *args, **kwargs):
            pass
        def run(self):
            return {"output_directory": str(tmp_path)}

    for module in (main_entry, diagnostic_entry):
        monkeypatch.setattr(module, "make_model_config", capture)
        monkeypatch.setattr(module, "DataLoader", Loader)
    monkeypatch.setattr(diagnostic_entry, "FabSimulation", Simulation)
    flags = ["--v1", "--policy", "fifo", "--days", "1", "--seed", "42"]
    if not failures:
        flags.append("--no-breakdown")
    monkeypatch.setattr(sys, "argv", ["main.py", *flags, "--validate-only"])
    main_entry.main()
    monkeypatch.setattr(sys, "argv", ["warmup_diagnostics.py", *flags, "--output", str(tmp_path)])
    assert diagnostic_entry.main() == 0
    for name in ("model_version", "policy", "enable_pm", "enable_breakdown", "release_mode",
                 "interruptible_maintenance"):
        assert getattr(seen[0], name) == getattr(seen[1], name), name
