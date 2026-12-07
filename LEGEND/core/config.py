"""LEGEND configuration. Every value can be overridden with a LEGEND_<NAME> environment variable."""
from __future__ import annotations

import os
from dataclasses import dataclass, fields


def _env(name: str, cast, default):
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        if cast is bool:
            return raw.strip().lower() in ("1", "true", "yes", "on")
        return cast(raw)
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class LegendConfig:
    max_bars_think: int = 6000          # newest bars analysed on the request path
    max_bars_total: int = 250000        # hard cap on a dataset
    atr_n: int = 14
    swing_atr_mult: float = 2.0         # a swing is confirmed after a reversal of this many ATRs
    min_bars_state: int = 30
    min_bars_structure: int = 60
    min_bars_regime: int = 120
    min_bars_dna: int = 500
    min_bars_history: int = 750
    outlier_z: float = 8.0
    gap_factor: float = 1.5             # a delta above this many intervals is a gap
    fresh_factor: float = 3.0           # current data may be at most this many intervals old
    analogue_k: int = 5
    mc_sims: int = 500
    seed: int = 1337
    cache_size: int = 16
    lessons_max: int = 200
    timeline_max: int = 300
    min_trades: int = 30                # below this a backtest is flagged as too small to judge
    speak: bool = True                  # LEGEND adds words to the answer only when it analysed real data
    allow_providers: bool = True        # call data providers that have been registered (none are built in)

    @classmethod
    def from_env(cls) -> "LegendConfig":
        return cls(**{f.name: _env("LEGEND_" + f.name.upper(), type(f.default), f.default) for f in fields(cls)})
