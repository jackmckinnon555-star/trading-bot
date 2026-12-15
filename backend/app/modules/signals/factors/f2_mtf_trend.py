"""F2 — Multi-timeframe trend alignment bonus.

Computes the sign of the 15-min and 1-hour return vs trailing windows. When
both timeframes agree with the 5-min direction, returns a positive score
(+1.0 strong agreement, +0.5 weak). When they disagree, returns negative.
"""
from __future__ import annotations

from app.modules.signals.base import Factor, FactorContext, SignalResult


class MtfTrendFactor:
    id = "F2_MTF_TREND"

    def score(self, ctx: FactorContext) -> SignalResult:
        c5 = ctx.closes_5m
        c15 = ctx.closes_15m
        c1h = ctx.closes_1h
        if len(c5) < 4 or len(c15) < 4 or len(c1h) < 2:
            return SignalResult(score=0.0)

        sgn5 = _sign(c5[-1] - c5[-3])
        sgn15 = _sign(c15[-1] - c15[-3])
        sgn1h = _sign(c1h[-1] - c1h[-2])

        agree_15 = sgn5 == sgn15 and sgn5 != 0
        agree_1h = sgn5 == sgn1h and sgn5 != 0

        score = 0.0
        tags: list[str] = []
        if agree_15 and agree_1h:
            score = 1.5 * sgn5
            tags.append("MTF ALIGNED")
        elif agree_15 or agree_1h:
            score = 0.5 * sgn5
        elif sgn15 != 0 and sgn1h != 0 and sgn15 == sgn1h and sgn15 != sgn5:
            # Both higher TFs disagree with the short — penalty.
            score = -1.0 * sgn5
            tags.append("MTF FIGHT")
        return SignalResult(score=max(-2.0, min(2.0, score)), tags=tags)


def _sign(x: float) -> int:
    if x > 0:
        return 1
    if x < 0:
        return -1
    return 0


_proto: Factor = MtfTrendFactor()
del _proto
