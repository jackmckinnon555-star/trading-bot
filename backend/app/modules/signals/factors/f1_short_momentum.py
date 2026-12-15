"""F1 — Short-horizon momentum.

Recent return over the last `lookback` 5-min bars, normalized by the rolling
return stdev. Captures intraday breakouts.

Per plan §11.2 risk #10: 2025 quant-wobble compressed momentum half-life to
5–15 minutes. Default lookback 6 bars (30 min) sits at the long end of that
window.
"""
from __future__ import annotations

import math

from app.modules.signals.base import Factor, FactorContext, SignalResult


class ShortMomentumFactor:
    id = "F1_SHORT_MOMENTUM"

    def __init__(self, *, lookback: int = 6):
        self.lookback = lookback

    def score(self, ctx: FactorContext) -> SignalResult:
        c = ctx.closes_5m
        if len(c) < self.lookback + 2:
            return SignalResult(score=0.0)

        ret = (c[-1] - c[-self.lookback - 1]) / c[-self.lookback - 1]
        # Normalize by stdev of recent bar-to-bar returns.
        rets = []
        for i in range(-self.lookback - 5, 0):
            prev = c[i - 1]
            if prev <= 0:
                continue
            rets.append((c[i] - prev) / prev)
        if len(rets) < 4:
            return SignalResult(score=0.0)
        mean = sum(rets) / len(rets)
        var = sum((r - mean) ** 2 for r in rets) / max(1, len(rets) - 1)
        std = math.sqrt(var) if var > 0 else 0.0
        if std <= 0:
            return SignalResult(score=0.0)
        z = ret / std
        score = max(-2.0, min(2.0, z))
        tags: list[str] = []
        if z >= 1.5:
            tags.append("STRONG MOMO")
        elif z >= 0.5:
            tags.append("MOMO")
        elif z <= -1.5:
            tags.append("STRONG NEG MOMO")
        return SignalResult(score=score, tags=tags, raw={"ret": ret, "z": z})


_proto: Factor = ShortMomentumFactor()
del _proto
