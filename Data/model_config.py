"""Shared model selection for interactive and diagnostic entry points."""
from Data.config import SimConfig


def make_model_config(model, *, policy="edd", enable_breakdown=True, **options):
    if model != "v1":
        raise ValueError("Only V1 is active; V2 is preserved under archive/v2")
    config = SimConfig(model_version=model, policy=policy,
                       enable_breakdown=enable_breakdown, **options)
    config.validate()
    return config
