"""Bar ring buffers + multi-timeframe aggregation.

Per plan §3.1 + Step 12 acceptance:
  - 250-bar 5min, 100-bar 15min, 60-bar 1h ring buffers per symbol.
  - Late 5m bars (>30s after expected close) log WARN but still update the
    affected bucket; subsequent buckets recompute from the next 5m close.
  - 5m → 15m at minute-of-hour ∈ {0, 15, 30, 45} boundaries.
  - 5m → 1h at minute-of-hour == 0 boundary.

The aggregator is push-based: the live bar stream calls `push_5m(bar)` and
the buffer rolls forward through the higher timeframes automatically.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import structlog

from app.modules.market_data.models import Bar

log = structlog.get_logger("md.ring")

# P.55 — 250 → 700 bars (~9 RTH trading days at 78 bars/day). The old
# cap held ~3.2 days, structurally below compute_rvol's min_days=5, so
# SMALL_CAP_RUNNER's RVOL baseline could never accumulate. Memory cost
# is trivial (~60 symbols × 700 slotted Bars).
CAP_5M = 700
CAP_15M = 100
CAP_1H = 60
# P.58 — the delayed feeds (yfinance ~15 min; Alpaca IEX/poll-overflow)
# make a 30 s threshold trip on EVERY bar (~10k WARNs in the operator
# log). Raise the threshold ABOVE the known feed delay so only a
# GENUINELY stalled feed warns; normal delayed bars are no longer
# "late". (The out-of-order guard below independently rejects truly
# stale/replayed bars, so data integrity doesn't depend on this.)
LATE_BAR_THRESHOLD = timedelta(minutes=25)
# Still rate-limited per symbol so a sustained stall surfaces
# periodically without flooding.
LATE_WARN_INTERVAL = timedelta(minutes=10)


def _floor_to(dt: datetime, minutes: int) -> datetime:
    """Floor `dt` down to the nearest `minutes` boundary (UTC)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    floored_min = (dt.minute // minutes) * minutes
    return dt.replace(minute=floored_min, second=0, microsecond=0)


@dataclass(slots=True)
class _Bucket:
    """Mutable accumulator for a higher-timeframe bar still being formed."""
    ts: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float
    vwap_num: float = 0.0
    vwap_den: float = 0.0

    def fold(self, b: Bar) -> None:
        self.high = max(self.high, b.high)
        self.low = min(self.low, b.low)
        self.close = b.close
        self.volume += b.volume
        if b.vwap is not None:
            self.vwap_num += b.vwap * b.volume
            self.vwap_den += b.volume

    def to_bar(self, symbol: str, timeframe: str) -> Bar:
        vwap = (
            self.vwap_num / self.vwap_den
            if self.vwap_den > 0
            else (self.open + self.high + self.low + self.close) / 4.0
        )
        return Bar(
            symbol=symbol,
            timeframe=timeframe,
            ts=self.ts,
            open=self.open,
            high=self.high,
            low=self.low,
            close=self.close,
            volume=self.volume,
            vwap=vwap,
        )


@dataclass
class SymbolRing:
    """Per-symbol multi-timeframe ring buffer."""
    symbol: str
    bars_5m: deque[Bar] = field(default_factory=lambda: deque(maxlen=CAP_5M))
    bars_15m: deque[Bar] = field(default_factory=lambda: deque(maxlen=CAP_15M))
    bars_1h: deque[Bar] = field(default_factory=lambda: deque(maxlen=CAP_1H))
    _bucket_15m: _Bucket | None = None
    _bucket_1h: _Bucket | None = None
    _last_late_warn_at: datetime | None = None

    def push_5m(self, bar: Bar) -> None:
        """Append a 5-minute bar and roll forward higher timeframes."""
        # Late-bar check — rate-limited per symbol (see LATE_WARN_INTERVAL).
        expected_close = bar.ts + timedelta(minutes=5)
        now = datetime.now(UTC)
        if now - expected_close > LATE_BAR_THRESHOLD:
            if (
                self._last_late_warn_at is None
                or now - self._last_late_warn_at > LATE_WARN_INTERVAL
            ):
                log.warning(
                    "ring.late_5m_bar",
                    symbol=self.symbol,
                    bar_ts=bar.ts.isoformat(),
                    lateness_s=(now - expected_close).total_seconds(),
                )
                self._last_late_warn_at = now

        # Out-of-order guard — replace if same timestamp; reject older.
        if self.bars_5m and bar.ts < self.bars_5m[-1].ts:
            log.warning(
                "ring.out_of_order_5m",
                symbol=self.symbol,
                bar_ts=bar.ts.isoformat(),
                last_ts=self.bars_5m[-1].ts.isoformat(),
            )
            return
        if self.bars_5m and bar.ts == self.bars_5m[-1].ts:
            self.bars_5m[-1] = bar
            # P.101 review 20 — a replacement (the REST poll re-pushes the
            # newest bar every minute; a forming bar is updated) must not be
            # folded in AGAIN: that doubled the 15m/1h volume and, for a :10
            # bar, appended a duplicate 15-min bar. Rebuild its buckets from
            # the 5-min bars they contain instead.
            self._rebuild_rolls_for(bar.ts)
            return
        self.bars_5m.append(bar)

        self._roll_15m(bar)
        self._roll_1h(bar)

    def _rebuild_rolls_for(self, ts: datetime) -> None:
        """P.101 review 20 — recompute the 15-min and 1-hour bars (open or
        already closed) whose bucket holds ``ts`` from the 5-min bars in it."""
        for minutes, attr, closed, tf in (
            (15, "_bucket_15m", self.bars_15m, "15Min"),
            (60, "_bucket_1h", self.bars_1h, "1H"),
        ):
            key = _floor_to(ts, minutes)
            members: list[Bar] = []
            for b in reversed(self.bars_5m):
                k = _floor_to(b.ts, minutes)
                if k == key:
                    members.append(b)
                elif k < key:
                    break
            if not members:
                continue
            members.reverse()
            b0 = members[0]
            bucket = _Bucket(
                ts=key,
                open=b0.open,
                high=b0.high,
                low=b0.low,
                close=b0.close,
                volume=b0.volume,
                vwap_num=(b0.vwap or 0.0) * b0.volume,
                vwap_den=b0.volume if b0.vwap is not None else 0.0,
            )
            for b in members[1:]:
                bucket.fold(b)
            cur = getattr(self, attr)
            if cur is not None and cur.ts == key:
                setattr(self, attr, bucket)
            elif closed and _floor_to(closed[-1].ts, minutes) == key:
                closed[-1] = bucket.to_bar(self.symbol, tf)

    def _roll_15m(self, bar: Bar) -> None:
        bucket_ts = _floor_to(bar.ts, 15)
        if self._bucket_15m is None or bucket_ts > self._bucket_15m.ts:
            if self._bucket_15m is not None:
                self.bars_15m.append(self._bucket_15m.to_bar(self.symbol, "15Min"))
            self._bucket_15m = _Bucket(
                ts=bucket_ts,
                open=bar.open,
                high=bar.high,
                low=bar.low,
                close=bar.close,
                volume=bar.volume,
                vwap_num=(bar.vwap or 0.0) * bar.volume,
                vwap_den=bar.volume if bar.vwap is not None else 0.0,
            )
        else:
            self._bucket_15m.fold(bar)

        # 5m bar at boundary minute (0/15/30/45) — close current bucket too.
        # Only do this when bucket has all 3 sub-bars (timestamps 0, 5, 10).
        if bar.ts.minute % 15 == 10:
            assert self._bucket_15m is not None
            self.bars_15m.append(self._bucket_15m.to_bar(self.symbol, "15Min"))
            self._bucket_15m = None

    def _roll_1h(self, bar: Bar) -> None:
        bucket_ts = _floor_to(bar.ts, 60)
        if self._bucket_1h is None or bucket_ts > self._bucket_1h.ts:
            if self._bucket_1h is not None:
                self.bars_1h.append(self._bucket_1h.to_bar(self.symbol, "1H"))
            self._bucket_1h = _Bucket(
                ts=bucket_ts,
                open=bar.open,
                high=bar.high,
                low=bar.low,
                close=bar.close,
                volume=bar.volume,
                vwap_num=(bar.vwap or 0.0) * bar.volume,
                vwap_den=bar.volume if bar.vwap is not None else 0.0,
            )
        else:
            self._bucket_1h.fold(bar)

        # 5m bar at minute 55 closes the current 1h bucket.
        if bar.ts.minute == 55:
            assert self._bucket_1h is not None
            self.bars_1h.append(self._bucket_1h.to_bar(self.symbol, "1H"))
            self._bucket_1h = None

    # ── helpers used by signal factors ──

    def closes(self, timeframe: str) -> list[float]:
        d = self._select(timeframe)
        return [b.close for b in d]

    def highs(self, timeframe: str) -> list[float]:
        d = self._select(timeframe)
        return [b.high for b in d]

    def lows(self, timeframe: str) -> list[float]:
        d = self._select(timeframe)
        return [b.low for b in d]

    def volumes(self, timeframe: str) -> list[float]:
        d = self._select(timeframe)
        return [b.volume for b in d]

    def last(self, timeframe: str) -> Bar | None:
        d = self._select(timeframe)
        return d[-1] if d else None

    def _select(self, timeframe: str) -> deque[Bar]:
        tf = timeframe.lower()
        if tf in {"5min", "5m"}:
            return self.bars_5m
        if tf in {"15min", "15m"}:
            return self.bars_15m
        if tf in {"1h", "1hour", "60min"}:
            return self.bars_1h
        raise ValueError(f"Unsupported timeframe: {timeframe}")


class RingBufferStore:
    """Top-level container — one SymbolRing per symbol."""

    def __init__(self) -> None:
        self._rings: dict[str, SymbolRing] = {}

    def get(self, symbol: str) -> SymbolRing:
        ring = self._rings.get(symbol)
        if ring is None:
            ring = SymbolRing(symbol=symbol)
            self._rings[symbol] = ring
        return ring

    def push_5m(self, bar: Bar) -> None:
        self.get(bar.symbol).push_5m(bar)

    def symbols(self) -> list[str]:
        return list(self._rings.keys())

    def remove(self, symbol: str) -> None:
        self._rings.pop(symbol, None)
