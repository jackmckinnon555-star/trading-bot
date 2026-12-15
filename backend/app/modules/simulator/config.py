"""Simulation configuration objects.

Inputs to a simulation run:
  - date range
  - universe (defaults to current production universe)
  - atr_stop_mult / atr_target_mult / hold_mult / min_score
  - per-factor weight overrides
  - starting equity, slippage assumption, monte carlo runs
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date


@dataclass(slots=True)
class SimConfig:
    start: date
    end: date
    universe: list[str] = field(default_factory=list)
    atr_stop_mult: float = 2.0
    atr_target_mult: float = 4.0
    hold_mult: float = 2.0
    min_score: float = 1.5
    factor_weights: dict[str, float] = field(default_factory=dict)
    starting_equity: float = 100_000.0
    slippage_bps: float = 5.0
    monte_carlo_runs: int = 1_000
    block_size: int = 5
    seed: int | None = None
