"""P.45.Z — ORB_BREAKOUT strategy unit tests.

Drives the strategy directly through `emit_proposals` with a stub
`PlatformCtx` + `MarketData`, exercising every gate end-to-end.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import AsyncIterator
from zoneinfo import ZoneInfo

import pytest

from app.modules.strategies.base import PlatformCtx, TradeProposal
from app.modules.strategies.orb_breakout import (
    ORBBreakoutConfig,
    ORBBreakoutStrategy,
)

ET = ZoneInfo("America/New_York")


@dataclass
class _Bar:
    symbol: str
    ts: datetime
    open: float = 100.0
    high: float = 100.0
    low: float = 100.0
    close: float = 100.0
    volume: int = 1000


@dataclass
class _StubMD:
    """Minimal MarketData stub matching what ORB calls."""

    bars: dict[str, _Bar] = field(default_factory=dict)
    atrs: dict[str, float] = field(default_factory=dict)
    spreads: dict[str, float] = field(default_factory=dict)

    def last_bar(self, symbol: str) -> _Bar | None:
        return self.bars.get(symbol)

    def atr(self, symbol: str) -> float | None:
        return self.atrs.get(symbol)

    # P.97 A2 — the range/ATR gate now reads the DAILY ATR (the cited
    # Zarattini & Aziz unit). Synthesize daily bars whose True Range is
    # exactly the fixture's `atrs` value so every test keeps meaning
    # "ATR = X".
    def daily_bars_cached(self, symbol: str, n: int = 2):
        from datetime import UTC, datetime, timedelta
        from types import SimpleNamespace

        a = self.atrs.get(symbol)
        if a is None:
            return []
        # P.97 review [10] — the strategy now drops today-dated daily
        # bars before the ATR (prior-day definition). Stamp each
        # synthesized bar on a distinct PRIOR calendar day so they all
        # survive the filter and `atrs={sym: X}` still means ATR = X.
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

    def median_spread_bps(self, symbol: str) -> float | None:
        return self.spreads.get(symbol)

    async def update_subscriptions(self, symbols):
        return None


def _ctx(*, now_et: datetime, md: _StubMD, regime: str | None = "UNKNOWN") -> PlatformCtx:
    return PlatformCtx(
        tenant_id="default",
        now=now_et.astimezone(UTC),
        equity=10_000.0,
        open_positions={},
        regime=regime,
        market_data=md,
        anthropic=None,
        finnhub=None,
    )


async def _collect(it: AsyncIterator[TradeProposal]) -> list[TradeProposal]:
    out: list[TradeProposal] = []
    async for p in it:
        out.append(p)
    return out


WEEKDAY = datetime(2026, 5, 26, tzinfo=ET)  # Tuesday
SAT = datetime(2026, 5, 23, tzinfo=ET)


def _at(day: datetime, hour: int, minute: int) -> datetime:
    return day.replace(hour=hour, minute=minute, second=0, microsecond=0)


# ─────────────── Phase 1: pre-OR ───────────────


@pytest.mark.asyncio
async def test_no_emit_before_rth_open():
    md = _StubMD()
    md.bars["AAPL"] = _Bar(symbol="AAPL", ts=_at(WEEKDAY, 9, 25))
    s = ORBBreakoutStrategy(universe=["AAPL"])
    proposals = await _collect(
        s.emit_proposals(_ctx(now_et=_at(WEEKDAY, 9, 0), md=md))
    )
    assert proposals == []
    assert "AAPL" not in s._orb  # no state created before open


# ─────────────── Phase 2: inside OR window ───────────────


@pytest.mark.asyncio
async def test_or_window_updates_high_low_no_emit():
    md = _StubMD()
    md.bars["AAPL"] = _Bar(
        symbol="AAPL",
        ts=_at(WEEKDAY, 9, 35),
        high=152.0,
        low=148.5,
        close=151.0,
    )
    s = ORBBreakoutStrategy(universe=["AAPL"])

    # First tick inside OR window: state seeded.
    proposals = await _collect(
        s.emit_proposals(_ctx(now_et=_at(WEEKDAY, 9, 40), md=md))
    )
    assert proposals == []
    assert s._orb["AAPL"].high == 152.0
    assert s._orb["AAPL"].low == 148.5

    # Second tick with a new bar that pushes high higher and low lower.
    md.bars["AAPL"] = _Bar(
        symbol="AAPL",
        ts=_at(WEEKDAY, 9, 50),
        high=153.0,
        low=147.0,
        close=150.0,
    )
    proposals = await _collect(
        s.emit_proposals(_ctx(now_et=_at(WEEKDAY, 9, 55), md=md))
    )
    assert proposals == []
    assert s._orb["AAPL"].high == 153.0
    assert s._orb["AAPL"].low == 147.0


# ─────────────── Phase 3: post-OR breakouts ───────────────


@pytest.mark.asyncio
async def test_upside_breakout_emits_long():
    md = _StubMD(atrs={"AAPL": 2.0})
    s = ORBBreakoutStrategy(universe=["AAPL"])
    # Seed an OR by ticking once inside the window.
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(WEEKDAY, 9, 35), high=152.0, low=148.0, close=150.0,
    )
    await _collect(
        s.emit_proposals(_ctx(now_et=_at(WEEKDAY, 9, 45), md=md))
    )
    # Now a post-OR bar closes ABOVE the high.
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(WEEKDAY, 10, 5), high=153.0, low=151.5, close=152.8,
    )
    proposals = await _collect(
        s.emit_proposals(_ctx(now_et=_at(WEEKDAY, 10, 6), md=md))
    )
    assert len(proposals) == 1
    p = proposals[0]
    assert p.side == "BUY"
    assert p.symbol == "AAPL"
    assert p.bracket.stop_price == 148.0     # OR low
    assert p.bracket.target_price > p.bracket.entry_price
    assert p.extra["orb_high"] == 152.0
    assert p.extra["orb_low"] == 148.0


@pytest.mark.asyncio
async def test_downside_breakout_emits_short():
    md = _StubMD(atrs={"AAPL": 2.0})
    s = ORBBreakoutStrategy(universe=["AAPL"])
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(WEEKDAY, 9, 35), high=152.0, low=148.0, close=150.0,
    )
    await _collect(s.emit_proposals(_ctx(now_et=_at(WEEKDAY, 9, 45), md=md)))
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(WEEKDAY, 10, 5), high=148.5, low=147.0, close=147.2,
    )
    proposals = await _collect(
        s.emit_proposals(_ctx(now_et=_at(WEEKDAY, 10, 6), md=md))
    )
    assert len(proposals) == 1
    p = proposals[0]
    assert p.side == "SELL"
    assert p.bracket.stop_price == 152.0     # OR high
    assert p.bracket.target_price < p.bracket.entry_price


@pytest.mark.asyncio
async def test_inside_range_no_emit():
    md = _StubMD(atrs={"AAPL": 2.0})
    s = ORBBreakoutStrategy(universe=["AAPL"])
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(WEEKDAY, 9, 35), high=152.0, low=148.0, close=150.0,
    )
    await _collect(s.emit_proposals(_ctx(now_et=_at(WEEKDAY, 9, 45), md=md)))
    # Close stays inside the range.
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(WEEKDAY, 10, 5), high=151.5, low=148.5, close=150.5,
    )
    proposals = await _collect(
        s.emit_proposals(_ctx(now_et=_at(WEEKDAY, 10, 6), md=md))
    )
    assert proposals == []


# ─────────────── Gates ───────────────


@pytest.mark.asyncio
async def test_one_emit_per_symbol_per_day():
    md = _StubMD(atrs={"AAPL": 2.0})
    s = ORBBreakoutStrategy(universe=["AAPL"])
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(WEEKDAY, 9, 35), high=152.0, low=148.0, close=150.0,
    )
    await _collect(s.emit_proposals(_ctx(now_et=_at(WEEKDAY, 9, 45), md=md)))
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(WEEKDAY, 10, 5), high=153.0, low=151.5, close=152.8,
    )
    first = await _collect(
        s.emit_proposals(_ctx(now_et=_at(WEEKDAY, 10, 6), md=md))
    )
    assert len(first) == 1
    # Second tick after emit — same symbol, still beyond range — must NOT re-emit.
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(WEEKDAY, 10, 10), high=154.0, low=152.5, close=153.5,
    )
    second = await _collect(
        s.emit_proposals(_ctx(now_et=_at(WEEKDAY, 10, 11), md=md))
    )
    assert second == []


@pytest.mark.asyncio
async def test_late_day_cutoff_no_emit():
    md = _StubMD(atrs={"AAPL": 2.0})
    s = ORBBreakoutStrategy(universe=["AAPL"])
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(WEEKDAY, 9, 35), high=152.0, low=148.0, close=150.0,
    )
    await _collect(s.emit_proposals(_ctx(now_et=_at(WEEKDAY, 9, 45), md=md)))
    # Post-OR, but past the 14:30 ET cutoff.
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(WEEKDAY, 14, 35), high=153.0, low=151.5, close=152.8,
    )
    proposals = await _collect(
        s.emit_proposals(_ctx(now_et=_at(WEEKDAY, 14, 40), md=md))
    )
    assert proposals == []


@pytest.mark.asyncio
async def test_weekend_no_emit():
    md = _StubMD(atrs={"AAPL": 2.0})
    s = ORBBreakoutStrategy(universe=["AAPL"])
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(SAT, 10, 5), high=153.0, low=148.0, close=152.8,
    )
    proposals = await _collect(
        s.emit_proposals(_ctx(now_et=_at(SAT, 10, 6), md=md))
    )
    assert proposals == []


@pytest.mark.asyncio
async def test_range_too_narrow_no_emit():
    # ATR=10, range width=0.5 → ratio 0.05, < min_range_atr_mult 0.3.
    md = _StubMD(atrs={"AAPL": 10.0})
    s = ORBBreakoutStrategy(universe=["AAPL"])
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(WEEKDAY, 9, 35), high=150.25, low=149.75, close=150.0,
    )
    await _collect(s.emit_proposals(_ctx(now_et=_at(WEEKDAY, 9, 45), md=md)))
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(WEEKDAY, 10, 5), high=151.0, low=150.3, close=150.9,
    )
    proposals = await _collect(
        s.emit_proposals(_ctx(now_et=_at(WEEKDAY, 10, 6), md=md))
    )
    assert proposals == []


@pytest.mark.asyncio
async def test_range_too_wide_no_emit():
    # ATR=1, range width=10 → ratio 10, > max_range_atr_mult 3.5 (P.50).
    md = _StubMD(atrs={"AAPL": 1.0})
    s = ORBBreakoutStrategy(universe=["AAPL"])
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(WEEKDAY, 9, 35), high=155.0, low=145.0, close=150.0,
    )
    await _collect(s.emit_proposals(_ctx(now_et=_at(WEEKDAY, 9, 45), md=md)))
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(WEEKDAY, 10, 5), high=156.0, low=155.5, close=155.8,
    )
    proposals = await _collect(
        s.emit_proposals(_ctx(now_et=_at(WEEKDAY, 10, 6), md=md))
    )
    assert proposals == []


@pytest.mark.asyncio
async def test_range_ratio_3_2_emits():
    """P.50 — a 3.2×ATR opening range emits under the new 3.5 cap (it
    was blocked under the old 3.0). Pins the widened bound."""
    md = _StubMD(atrs={"AAPL": 1.0})
    s = ORBBreakoutStrategy(universe=["AAPL"])
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(WEEKDAY, 9, 35), high=153.2, low=150.0, close=151.5,
    )
    await _collect(s.emit_proposals(_ctx(now_et=_at(WEEKDAY, 9, 45), md=md)))
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(WEEKDAY, 10, 5), high=153.6, low=153.3, close=153.5,
    )
    proposals = await _collect(
        s.emit_proposals(_ctx(now_et=_at(WEEKDAY, 10, 6), md=md))
    )
    assert len(proposals) == 1
    assert proposals[0].side == "BUY"


@pytest.mark.asyncio
async def test_range_ratio_3_6_no_emit():
    """P.50 — just over the new 3.5 cap still blocks."""
    md = _StubMD(atrs={"AAPL": 1.0})
    s = ORBBreakoutStrategy(universe=["AAPL"])
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(WEEKDAY, 9, 35), high=153.6, low=150.0, close=151.5,
    )
    await _collect(s.emit_proposals(_ctx(now_et=_at(WEEKDAY, 9, 45), md=md)))
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(WEEKDAY, 10, 5), high=154.0, low=153.7, close=153.9,
    )
    proposals = await _collect(
        s.emit_proposals(_ctx(now_et=_at(WEEKDAY, 10, 6), md=md))
    )
    assert proposals == []


@pytest.mark.asyncio
async def test_wrong_regime_no_emit():
    md = _StubMD(atrs={"AAPL": 2.0})
    s = ORBBreakoutStrategy(universe=["AAPL"])
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(WEEKDAY, 9, 35), high=152.0, low=148.0, close=150.0,
    )
    await _collect(
        s.emit_proposals(
            _ctx(now_et=_at(WEEKDAY, 9, 45), md=md, regime="CHOPPY")
        )
    )
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(WEEKDAY, 10, 5), high=153.0, low=151.5, close=152.8,
    )
    proposals = await _collect(
        s.emit_proposals(
            _ctx(now_et=_at(WEEKDAY, 10, 6), md=md, regime="CHOPPY")
        )
    )
    assert proposals == []


@pytest.mark.asyncio
async def test_missing_atr_no_emit():
    # ATR is None.
    md = _StubMD(atrs={})
    s = ORBBreakoutStrategy(universe=["AAPL"])
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(WEEKDAY, 9, 35), high=152.0, low=148.0, close=150.0,
    )
    await _collect(s.emit_proposals(_ctx(now_et=_at(WEEKDAY, 9, 45), md=md)))
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(WEEKDAY, 10, 5), high=153.0, low=151.5, close=152.8,
    )
    proposals = await _collect(
        s.emit_proposals(_ctx(now_et=_at(WEEKDAY, 10, 6), md=md))
    )
    assert proposals == []


# ─────────────── New-day reset ───────────────


@pytest.mark.asyncio
async def test_new_trading_day_resets_state():
    md = _StubMD(atrs={"AAPL": 2.0})
    s = ORBBreakoutStrategy(universe=["AAPL"])
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(WEEKDAY, 9, 35), high=152.0, low=148.0, close=150.0,
    )
    await _collect(s.emit_proposals(_ctx(now_et=_at(WEEKDAY, 9, 45), md=md)))
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(WEEKDAY, 10, 5), high=153.0, low=151.5, close=152.8,
    )
    first = await _collect(
        s.emit_proposals(_ctx(now_et=_at(WEEKDAY, 10, 6), md=md))
    )
    assert len(first) == 1

    # Next trading day: state should reset; a new OR is tracked.
    next_day = WEEKDAY + timedelta(days=1)  # Wed
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(next_day, 9, 35), high=160.0, low=158.0, close=159.0,
    )
    await _collect(
        s.emit_proposals(_ctx(now_et=_at(next_day, 9, 45), md=md))
    )
    state = s._orb["AAPL"]
    assert state.trading_date == next_day.date()
    assert state.high == 160.0
    assert state.low == 158.0


# ─────────────── Sizing sanity ───────────────


@pytest.mark.asyncio
async def test_emits_canonical_risk_fraction():
    """ORB emits `fraction_equity = base_risk_per_trade_pct` (the RISK
    fraction; the sizer applies the stop distance to compute qty).
    Wider/narrower OR width does NOT change the emitted fraction — it
    changes the qty inside the sizer."""
    cfg = ORBBreakoutConfig()
    md = _StubMD(atrs={"AAPL": 2.0})
    s = ORBBreakoutStrategy(universe=["AAPL"], config=cfg)
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(WEEKDAY, 9, 35), high=152.0, low=148.0, close=150.0,
    )
    await _collect(s.emit_proposals(_ctx(now_et=_at(WEEKDAY, 9, 45), md=md)))
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(WEEKDAY, 10, 5), high=153.0, low=151.5, close=152.8,
    )
    p = (await _collect(
        s.emit_proposals(_ctx(now_et=_at(WEEKDAY, 10, 6), md=md))
    ))[0]
    assert p.size_hint.fraction_equity == cfg.base_risk_per_trade_pct
