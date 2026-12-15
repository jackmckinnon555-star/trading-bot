"""ATR (Average True Range) — Wilder's smoothing.

Reference: J. Welles Wilder Jr. (1978), "New Concepts in Technical Trading
Systems".

Formula:
    TR_t = max(high_t - low_t, |high_t - close_{t-1}|, |low_t - close_{t-1}|)
    ATR_1     = mean(TR_1..TR_period)               # seed
    ATR_t     = (ATR_{t-1} * (period-1) + TR_t) / period   # Wilder smoothing

This is NOT a simple moving average — it's a recursive smoother equivalent
to an EMA with α = 1/period. Required for the 56-combo optimizer to match
LinkedIn-post numbers exactly.
"""
from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass


def true_range(high: float, low: float, prev_close: float) -> float:
    return max(high - low, abs(high - prev_close), abs(low - prev_close))


def atr(
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    period: int = 14,
) -> list[float]:
    """Return ATR for each bar starting at index `period - 1`.

    Output list has the same length as inputs; positions before the seed are
    NaN (returned as math.nan equivalents — we use float('nan')).
    """
    n = len(closes)
    if n != len(highs) or n != len(lows):
        raise ValueError("highs/lows/closes must be same length")
    if n < period or period < 1:
        return [float("nan")] * n

    out: list[float] = [float("nan")] * n
    # Build TRs (TR_1 needs prev_close — for index 0 we use highs[0]-lows[0])
    trs: list[float] = []
    for i in range(n):
        if i == 0:
            trs.append(highs[i] - lows[i])
        else:
            trs.append(true_range(highs[i], lows[i], closes[i - 1]))

    # Seed ATR with simple mean of first `period` TRs.
    seed = sum(trs[:period]) / period
    out[period - 1] = seed
    prev = seed
    for i in range(period, n):
        prev = (prev * (period - 1) + trs[i]) / period
        out[i] = prev
    return out


@dataclass(slots=True)
class WilderATR:
    """Streaming variant — push one bar at a time. Use this in the engine
    so we don't recompute the full series on every tick.
    """
    period: int
    _seed_buf: list[float]
    _value: float | None
    _prev_close: float | None

    def __init__(self, period: int = 14) -> None:
        if period < 1:
            raise ValueError("period must be >= 1")
        self.period = period
        self._seed_buf = []
        self._value = None
        self._prev_close = None

    def push(self, high: float, low: float, close: float) -> float | None:
        tr = high - low if self._prev_close is None else true_range(high, low, self._prev_close)
        self._prev_close = close

        if self._value is None:
            self._seed_buf.append(tr)
            if len(self._seed_buf) >= self.period:
                self._value = sum(self._seed_buf) / self.period
                self._seed_buf.clear()
            return self._value
        self._value = (self._value * (self.period - 1) + tr) / self.period
        return self._value

    @property
    def value(self) -> float | None:
        return self._value

    def reset(self) -> None:
        self._seed_buf.clear()
        self._value = None
        self._prev_close = None

    @classmethod
    def from_history(
        cls,
        highs: Iterable[float],
        lows: Iterable[float],
        closes: Iterable[float],
        period: int = 14,
    ) -> WilderATR:
        inst = cls(period=period)
        for h, l, c in zip(highs, lows, closes, strict=False):
            inst.push(h, l, c)
        return inst
