"""F3 — AboveVWAP factor.

The price-above-VWAP signal is a baseline intraday regime filter. We measure
the z-score of (last_price - vwap) divided by the rolling stdev of bar
returns over the last `lookback` bars (default 20).

Score interpretation:
  > +1σ : strong "above VWAP" — emit "ABOVE VWAP" tag, score in [+0.5, +2.0]
  > 0   : weak above
  < 0   : below VWAP — score negative
  < -1σ : strong "below VWAP" — emit "BELOW VWAP" tag

Returns a SignalResult clipped to [-2, +2].
"""
from __future__ import annotations

import math

from app.modules.signals.base import Factor, FactorContext, SignalResult


class AboveVwapFactor:
    id = "F3_ABOVE_VWAP"

    def __init__(self, *, lookback: int = 20):
        self.lookback = lookback

    def score(self, ctx: FactorContext) -> SignalResult:
        if ctx.vwap_5m is None or ctx.last_price <= 0 or ctx.vwap_5m <= 0:
            return SignalResult(score=0.0, tags=[])

        closes = ctx.closes_5m
        if len(closes) < self.lookback + 1:
            # Not enough data — return weak neutral
            return SignalResult(score=0.0, tags=[])

        # Compute return-based stdev for normalization.
        rets = []
        for i in range(-self.lookback, 0):
            prev = closes[i - 1]
            cur = closes[i]
            if prev <= 0:
                continue
            rets.append((cur - prev) / prev)
        if len(rets) < 5:
            return SignalResult(score=0.0, tags=[])
        mean = sum(rets) / len(rets)
        var = sum((r - mean) ** 2 for r in rets) / max(1, len(rets) - 1)
        std = math.sqrt(var) if var > 0 else 0.0
        if std <= 0:
            return SignalResult(score=0.0, tags=[])

        # Normalized distance of last price from VWAP, in stdevs of bar return.
        diff = (ctx.last_price - ctx.vwap_5m) / ctx.vwap_5m
        z = diff / std

        score = max(-2.0, min(2.0, z))
        tags: list[str] = []
        if z >= 1.0:
            tags.append("ABOVE VWAP")
        elif z <= -1.0:
            tags.append("BELOW VWAP")
        return SignalResult(
            score=score,
            tags=tags,
            raw={"diff": diff, "std": std, "z": z},
        )


# Conformance check at import time (Protocol validation).
_proto: Factor = AboveVwapFactor()
del _proto
