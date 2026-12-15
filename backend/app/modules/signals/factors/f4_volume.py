"""F4 — Volume thrust.

Relative volume (current bar vs trailing 20-bar mean) z-scored against the
distribution of relative volumes. Emits "HIGH VOL" when ratio ≥ 1.8.
"""
from __future__ import annotations

import math

from app.modules.signals.base import Factor, FactorContext, SignalResult


class VolumeFactor:
    id = "F4_VOLUME"

    def __init__(self, *, lookback: int = 20):
        self.lookback = lookback

    def score(self, ctx: FactorContext) -> SignalResult:
        rv = ctx.relative_volume
        if rv is None or rv <= 0:
            return SignalResult(score=0.0)

        # Build distribution of recent relative volumes for z-score.
        v = ctx.volumes_5m
        if len(v) < self.lookback + 5:
            # fall back to simple rule: rv >= 1.8 → +1, rv >= 3 → +2
            if rv >= 3.0:
                return SignalResult(score=2.0, tags=["EXTREME VOL"])
            if rv >= 1.8:
                return SignalResult(score=1.0, tags=["HIGH VOL"])
            return SignalResult(score=0.0)

        ratios: list[float] = []
        for i in range(-self.lookback, 0):
            window = v[i - self.lookback : i]
            if not window:
                continue
            avg = sum(window) / len(window)
            if avg > 0:
                ratios.append(v[i] / avg)
        if len(ratios) < 5:
            return SignalResult(score=0.0)
        mean = sum(ratios) / len(ratios)
        var = sum((x - mean) ** 2 for x in ratios) / max(1, len(ratios) - 1)
        std = math.sqrt(var) if var > 0 else 0.0
        if std <= 0:
            return SignalResult(score=0.0)
        z = (rv - mean) / std
        score = max(-2.0, min(2.0, z))
        tags: list[str] = []
        if rv >= 3.0:
            tags.append("EXTREME VOL")
        elif rv >= 1.8:
            tags.append("HIGH VOL")
        elif rv <= 0.4:
            tags.append("LOW VOL")
        return SignalResult(score=score, tags=tags, raw={"rv": rv, "z": z})


_proto: Factor = VolumeFactor()
del _proto
