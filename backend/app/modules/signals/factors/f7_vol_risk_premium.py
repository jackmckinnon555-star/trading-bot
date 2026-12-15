"""F7 — Volatility risk premium proxy.

Compares short-window realized volatility to a longer baseline. When short
< baseline (vol contraction), markets often extend trends — reward.
When short > baseline (vol expansion), reverse — penalty for entry.
"""
from __future__ import annotations

import math

from app.modules.signals.base import Factor, FactorContext, SignalResult


class VolRiskPremiumFactor:
    id = "F7_VOL_RISK_PREMIUM"

    def __init__(self, *, short: int = 6, long: int = 30):
        self.short = short
        self.long = long

    def score(self, ctx: FactorContext) -> SignalResult:
        c = ctx.closes_5m
        if len(c) < self.long + 2:
            return SignalResult(score=0.0)
        rets = []
        for i in range(-self.long, 0):
            prev = c[i - 1]
            if prev <= 0:
                continue
            rets.append((c[i] - prev) / prev)
        if len(rets) < self.long - 2:
            return SignalResult(score=0.0)
        short_w = rets[-self.short :]
        long_w = rets
        sigma_short = _std(short_w)
        sigma_long = _std(long_w)
        if sigma_long <= 0:
            return SignalResult(score=0.0)
        ratio = sigma_short / sigma_long
        # ratio < 0.7 → contraction → +1; ratio > 1.5 → expansion → -1
        if ratio <= 0.5:
            return SignalResult(score=1.5, tags=["VOL CONTRACTION"], raw={"ratio": ratio})
        if ratio <= 0.7:
            return SignalResult(score=1.0, tags=["VOL CONTRACTION"], raw={"ratio": ratio})
        if ratio >= 1.5:
            return SignalResult(score=-1.5, tags=["VOL EXPANSION"], raw={"ratio": ratio})
        if ratio >= 1.2:
            return SignalResult(score=-0.5, tags=["VOL EXPANSION"], raw={"ratio": ratio})
        return SignalResult(score=0.0, raw={"ratio": ratio})


def _std(xs: list[float]) -> float:
    if len(xs) < 2:
        return 0.0
    m = sum(xs) / len(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))


_proto: Factor = VolRiskPremiumFactor()
del _proto
