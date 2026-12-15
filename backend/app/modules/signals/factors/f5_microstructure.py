"""F5 — Microstructure (spread + (when available) imbalance).

Penalizes wide spreads and rewards tight quotes. When `quote_spread_bps` is
None (e.g. backtest replay or quote service unavailable), returns 0 score
gracefully (per Step 19 acceptance: "falls back gracefully if quote data
unavailable").
"""
from __future__ import annotations

from app.modules.signals.base import Factor, FactorContext, SignalResult


class MicrostructureFactor:
    id = "F5_MICROSTRUCTURE"

    def __init__(self, *, tight_bps: float = 2.0, wide_bps: float = 8.0):
        self.tight_bps = tight_bps
        self.wide_bps = wide_bps

    def score(self, ctx: FactorContext) -> SignalResult:
        s = ctx.quote_spread_bps
        if s is None or s <= 0:
            return SignalResult(score=0.0)
        # Map [tight_bps, wide_bps] linearly to [+1, -2]
        if s <= self.tight_bps:
            return SignalResult(score=1.0, tags=["TIGHT QUOTE"])
        if s >= self.wide_bps:
            return SignalResult(score=-2.0, tags=["WIDE QUOTE"])
        # Linear interpolation
        frac = (s - self.tight_bps) / (self.wide_bps - self.tight_bps)
        score = 1.0 - 3.0 * frac  # 1 → -2
        return SignalResult(score=score, raw={"spread_bps": s})


_proto: Factor = MicrostructureFactor()
del _proto
