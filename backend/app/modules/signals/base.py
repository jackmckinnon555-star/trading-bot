"""Signal factor base class + result type.

Each factor is a class that exposes:
  - id           : short identifier (used as IC tracker key)
  - score(ctx)   : returns a SignalResult — score in [-2, +2] + tags

The SignalEngine (Step 20) cross-section z-scores per factor across the
universe and combines via a weighted sum + non-linear interactions.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass(slots=True)
class SignalResult:
    score: float
    tags: list[str] = field(default_factory=list)
    raw: dict[str, float] = field(default_factory=dict)

    def clip(self, lo: float = -2.0, hi: float = 2.0) -> SignalResult:
        if self.score < lo:
            self.score = lo
        elif self.score > hi:
            self.score = hi
        return self


@dataclass(slots=True)
class FactorContext:
    """Per-symbol scoring context. Built by the engine each tick."""
    symbol: str
    closes_5m: list[float]
    highs_5m: list[float]
    lows_5m: list[float]
    volumes_5m: list[float]
    vwap_5m: float | None
    closes_15m: list[float]
    closes_1h: list[float]
    last_price: float
    atr14: float | None
    quote_spread_bps: float | None
    relative_volume: float | None
    regime: str | None


class Factor(Protocol):
    id: str

    def score(self, ctx: FactorContext) -> SignalResult: ...
