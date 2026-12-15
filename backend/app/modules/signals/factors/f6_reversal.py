"""F6 — Mean-reversion / counter-trend.

When the last bar's z-scored move is ≥ 2σ, emits a small reversal score in
the OPPOSITE direction (-0.5 of the move's z-score). Captures the
"overextension" pattern that precedes intraday pullbacks.
"""
from __future__ import annotations

import math

from app.modules.signals.base import Factor, FactorContext, SignalResult


class ReversalFactor:
    id = "F6_REVERSAL"

    def __init__(self, *, lookback: int = 30, threshold_sigma: float = 2.0):
        self.lookback = lookback
        self.threshold_sigma = threshold_sigma

    def score(self, ctx: FactorContext) -> SignalResult:
        c = ctx.closes_5m
        if len(c) < self.lookback + 2:
            return SignalResult(score=0.0)
        rets = []
        for i in range(-self.lookback, 0):
            prev = c[i - 1]
            if prev <= 0:
                continue
            rets.append((c[i] - prev) / prev)
        if len(rets) < 5:
            return SignalResult(score=0.0)
        mean = sum(rets) / len(rets)
        var = sum((r - mean) ** 2 for r in rets) / max(1, len(rets) - 1)
        std = math.sqrt(var) if var > 0 else 0.0
        if std <= 0:
            return SignalResult(score=0.0)
        last_ret = rets[-1]
        z = last_ret / std
        if abs(z) < self.threshold_sigma:
            return SignalResult(score=0.0)
        # Anti-momentum sign with half magnitude.
        score = -0.5 * max(-2.0, min(2.0, z))
        tags = ["OVEREXTENDED UP"] if z > 0 else ["OVEREXTENDED DOWN"]
        return SignalResult(score=score, tags=tags, raw={"z": z})


_proto: Factor = ReversalFactor()
del _proto
