"""Preset strategy parameters."""
from __future__ import annotations

from .strategy import StrategyParams


def preset_params(name: str, micro_weight: float) -> StrategyParams:
    common = dict(micro_weight=micro_weight)
    if name == "goto":
        return StrategyParams(base_half_bps=2.0, vol_cover=0.8, tox_sensitivity=0.8,
                              max_half_bps=40.0, skew_scale=0.6, **common)
    if name == "hulk":
        return StrategyParams(base_half_bps=6.0, vol_cover=1.5, tox_sensitivity=1.5,
                              max_half_bps=120.0, skew_scale=0.8, **common)
    if name == "guru":
        return StrategyParams(base_half_bps=3.0, vol_cover=2.0, tox_sensitivity=0.5,
                              max_half_bps=200.0, skew_scale=0.4, **common)
    # maker / default
    return StrategyParams(base_half_bps=4.0, vol_cover=1.0, tox_sensitivity=1.0,
                          max_half_bps=60.0, skew_scale=0.5, **common)


PRESETS = ("maker", "goto", "hulk", "guru")
