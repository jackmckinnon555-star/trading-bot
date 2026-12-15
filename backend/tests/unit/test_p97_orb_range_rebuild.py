"""P.97 A2 — ORB survives restarts + measures its band in the cited unit.

The opening range lived only in memory and was built ONLY while the
process was up during 9:30–10:00 ET — a boot at 10:05 meant `no_range`
for the whole session, every session (why ORB was silent in every book
since Jun 10 on a restart-prone box). The range is now rebuilt at lock
time from the ring's own `today_bars`. Separately, the range/ATR band —
cited from Zarattini & Aziz, who define it against the DAILY ATR — was
being fed the 5-minute ATR (a ~3-5x overstatement); the gate now reads a
daily ATR(14) and the 5-min `MarketData.atr()` is no longer consulted.
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.modules.strategies.base import PlatformCtx, TradeProposal
from app.modules.strategies.orb_breakout import ORBBreakoutStrategy

ET = ZoneInfo("America/New_York")
WEEKDAY = datetime(2026, 9, 1, tzinfo=ET)  # Tuesday


def _at(hour: int, minute: int) -> datetime:
    return WEEKDAY.replace(hour=hour, minute=minute, second=0, microsecond=0)


@dataclass
class _Bar:
    symbol: str
    ts: datetime
    open: float = 100.0
    high: float = 100.0
    low: float = 100.0
    close: float = 100.0
    volume: float = 1000.0


@dataclass
class _MD:
    bars: dict[str, _Bar] = field(default_factory=dict)
    ring: dict[str, list[_Bar]] = field(default_factory=dict)
    daily_atr: float = 2.0
    five_min_atr_calls: int = 0

    def last_bar(self, symbol: str):
        return self.bars.get(symbol)

    def today_bars(self, symbol: str):
        return list(self.ring.get(symbol, []))

    def atr(self, symbol: str):  # the 5-MIN ATR — must no longer be read
        self.five_min_atr_calls += 1
        return 0.25

    def daily_bars_cached(self, symbol: str, n: int = 2):
        from datetime import UTC, datetime, timedelta

        a = self.daily_atr
        # P.97 review [10] — prior-day-dated bars survive the today-drop.
        base = datetime(2020, 1, 1, tzinfo=UTC)
        return [
            SimpleNamespace(
                high=100.0 + a / 2.0,
                low=100.0 - a / 2.0,
                close=100.0,
                ts=base + timedelta(days=i),
            )
            for i in range(n)
        ]

    async def update_subscriptions(self, symbols):
        return None


def _ctx(*, now_et: datetime, md: _MD) -> PlatformCtx:
    return PlatformCtx(
        tenant_id="default",
        now=now_et.astimezone(UTC),
        equity=10_000.0,
        open_positions={},
        regime="UNKNOWN",
        market_data=md,
        anthropic=None,
        finnhub=None,
    )


async def _collect(it: AsyncIterator[TradeProposal]) -> list[TradeProposal]:
    return [p async for p in it]


def _or_window_ring(sym: str) -> list[_Bar]:
    """Six 5-min buckets 9:30–9:55 inclusive — the FULL 30-min window,
    including the 09:55 bucket the old incremental fold could never see
    (it only closes after 10:00)."""
    bars = []
    highs = [151.0, 151.5, 151.2, 151.8, 151.6, 152.0]  # 09:55 sets the high
    lows = [149.0, 148.8, 149.1, 148.5, 148.9, 148.6]   # 09:45 sets the low
    for i, (h, lo) in enumerate(zip(highs, lows, strict=True)):
        bars.append(
            _Bar(
                symbol=sym,
                ts=_at(9, 30 + 5 * i),
                high=h,
                low=lo,
                close=(h + lo) / 2,
            )
        )
    return bars


@pytest.mark.asyncio
async def test_range_rebuilt_after_a_post_window_boot():
    """The exact silent-killer scenario: the process boots at 10:05 with
    NO in-memory range. The ring has the session's bars, so the range is
    rebuilt and a genuine breakout emits."""
    md = _MD()
    md.ring["AAPL"] = _or_window_ring("AAPL")
    # A post-OR bar closing above the (rebuilt) high of 152.0 by a full
    # strength margin.
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(10, 5), high=153.5, low=152.2, close=153.4,
    )
    s = ORBBreakoutStrategy(universe=["AAPL"])
    assert s._orb == {}  # fresh process — the old code skipped all session
    props = await _collect(s.emit_proposals(_ctx(now_et=_at(10, 6), md=md)))
    assert len(props) == 1
    assert props[0].side == "BUY"
    # The rebuilt range carries the full window's extremes.
    assert s._orb["AAPL"].high == 152.0
    assert s._orb["AAPL"].low == 148.5


@pytest.mark.asyncio
async def test_rebuild_recovers_the_0955_bucket():
    """A process up the whole window still under-measured the range: the
    09:55 bucket only closes ~10:00+, after Phase 2 stops folding. The
    lock-time rebuild reads the complete window from the ring."""
    md = _MD()
    ring = _or_window_ring("AAPL")
    md.ring["AAPL"] = ring
    s = ORBBreakoutStrategy(universe=["AAPL"])
    # Simulate the old incremental Phase-2 result: only the first five
    # buckets folded (high 151.8, not the 09:55 bucket's 152.0).
    from app.modules.strategies.orb_breakout import OpeningRange

    partial = OpeningRange(symbol="AAPL", trading_date=WEEKDAY.date())
    partial.high, partial.low = 151.8, 148.5
    s._orb["AAPL"] = partial  # unlocked → rebuilt at first Phase-3 tick

    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(10, 5), high=151.95, low=151.5, close=151.9,
    )
    props = await _collect(s.emit_proposals(_ctx(now_et=_at(10, 6), md=md)))
    # 151.9 would have "broken out" of the truncated 151.8 high — but the
    # true range top is 152.0, so no breakout.
    assert props == []
    assert s._orb["AAPL"].high == 152.0


@pytest.mark.asyncio
async def test_five_min_atr_no_longer_consulted():
    """The units fix pin: the gate reads the daily ATR; the 5-min
    `MarketData.atr()` (which overstated the band input ~3-5x) must not
    be called on the emit path."""
    md = _MD()
    md.ring["AAPL"] = _or_window_ring("AAPL")
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(10, 5), high=153.5, low=152.2, close=153.4,
    )
    s = ORBBreakoutStrategy(universe=["AAPL"])
    props = await _collect(s.emit_proposals(_ctx(now_et=_at(10, 6), md=md)))
    assert len(props) == 1
    assert md.five_min_atr_calls == 0
    # Sanity: width 3.5 ÷ daily ATR 2.0 = 1.75 — inside [0.30, 3.50].
    # Under the old 5-min ATR (0.25) the same range read 14×ATR and was
    # rejected as "already moved".


class _FakeEngineState:
    def __init__(self):
        self.data = {}

    async def get(self, key, default=None):
        return self.data.get(key, default)

    async def set(self, key, value):
        self.data[key] = value


@pytest.mark.asyncio
async def test_range_not_locked_until_grace_past_the_window():
    """P.97 review [7] — a rebuild on the very first post-10:00 tick must
    NOT lock (the 09:55 bucket, closing ~10:00+, may not have landed).
    The range stays unlocked + keeps rebuilding until the lock grace, so
    a late-arriving final bar can still widen it."""
    md = _MD()
    # Ring is missing the 09:55 bucket at 10:01 (only five buckets), then
    # it arrives by 10:03.
    ring5 = _or_window_ring("AAPL")[:5]  # 9:30–9:50, high 151.8
    md.ring["AAPL"] = ring5
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(10, 5), high=153.5, low=152.2, close=153.4,
    )
    s = ORBBreakoutStrategy(universe=["AAPL"])

    # 10:01 — inside the 2-min grace: no lock, no emit, range still forming.
    props = await _collect(s.emit_proposals(_ctx(now_et=_at(10, 1), md=md)))
    assert props == []
    assert not s._orb.get("AAPL") or not s._orb["AAPL"].locked

    # The 09:55 bucket lands (high 152.0). At 10:03 (past grace) the range
    # locks with the FULL window's high — never the truncated 151.8.
    md.ring["AAPL"] = _or_window_ring("AAPL")
    props = await _collect(s.emit_proposals(_ctx(now_et=_at(10, 3), md=md)))
    assert len(props) == 1
    assert s._orb["AAPL"].locked
    assert s._orb["AAPL"].high == 152.0


@pytest.mark.asyncio
async def test_emitted_today_survives_a_restart():
    """P.97 review [9] — A2 made the range restart-durable, so the
    one-entry-per-session guard must ALSO persist, else a restart would
    re-enter a symbol already traded today."""
    store = _FakeEngineState()

    def _ctx_es(now_et):
        c = _ctx(now_et=now_et, md=md)
        object.__setattr__(c, "engine_state_repo", store)
        return c

    md = _MD()
    md.ring["AAPL"] = _or_window_ring("AAPL")
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(10, 5), high=153.5, low=152.2, close=153.4,
    )
    s1 = ORBBreakoutStrategy(universe=["AAPL"])
    props = await _collect(s1.emit_proposals(_ctx_es(_at(10, 6))))
    assert len(props) == 1
    assert store.data.get(
        "strategy_ORB_BREAKOUT_emitted_today", {}
    ).get("AAPL") == WEEKDAY.date().isoformat()

    # "Restart": a fresh instance over the same engine_state + same ring.
    s2 = ORBBreakoutStrategy(universe=["AAPL"])
    await s2.warmup(_ctx_es(_at(10, 7)))
    assert s2._emitted_today.get("AAPL") == WEEKDAY.date()
    props2 = await _collect(s2.emit_proposals(_ctx_es(_at(10, 8))))
    assert props2 == [], "a restart must NOT enable a second same-session entry"
