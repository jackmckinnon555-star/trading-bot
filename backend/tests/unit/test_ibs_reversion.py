"""P.73.E / p46.1 — IBS_REVERSION daily internal-bar-strength mean-reversion.

Gate behaviour + the pure IBS indicator + an end-to-end bar-replay backtest
(proving the strategy is honestly backtestable on daily bars via the P.60.B
harness). LONG-ONLY on liquid index ETFs.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.modules.market_data.models import Bar
from app.modules.strategies.bar_replay import BarReplayBacktest, ReplayMarketData
from app.modules.strategies.ibs_reversion import (
    IBSReversionStrategy,
    compute_ibs,
)


def _bar(symbol: str, ts: datetime, o: float, h: float, lo: float, c: float,
         v: float = 1_000_000) -> Bar:
    return Bar(symbol=symbol, timeframe="1D", ts=ts, open=o, high=h, low=lo,
               close=c, volume=v)


def _series(symbol: str, ohlc: list[tuple[float, float, float, float]]) -> list[Bar]:
    """Weekday-stamped daily bars from explicit (open, high, low, close) tuples."""
    d = datetime(2023, 1, 2, tzinfo=UTC)  # Monday
    out = []
    for (o, h, lo, c) in ohlc:
        while d.weekday() >= 5:
            d += timedelta(days=1)
        out.append(_bar(symbol, d, o, h, lo, c))
        d += timedelta(days=1)
    return out


def _mid_bars(symbol: str, n: int) -> list[tuple[float, float, float, float]]:
    # IBS = 0.5 (close in the middle of the range) → never triggers.
    return [(100.0, 101.0, 99.0, 100.0) for _ in range(n)]


def _ctx(md, *, regime="BULL"):
    # 14:30 UTC == 10:30 ET (EDT) — inside the 09:45-15:30 ET entry window.
    now = datetime(2024, 6, 18, 14, 30, tzinfo=UTC)  # a Tuesday
    return SimpleNamespace(
        tenant_id="default", now=now, equity=100_000, open_positions={},
        regime=regime, market_data=md, anthropic=None, finnhub=None,
        engine_state_repo=None, audit_logger=None,
    )


async def _emit(strat, ctx):
    return [p async for p in strat.emit_proposals(ctx)]


def test_compute_ibs_math():
    # close at the low → 0; at the high → 1; middle → 0.5; degenerate → None.
    assert compute_ibs(101.0, 99.0, 99.0) == pytest.approx(0.0)
    assert compute_ibs(101.0, 99.0, 101.0) == pytest.approx(1.0)
    assert compute_ibs(101.0, 99.0, 100.0) == pytest.approx(0.5)
    assert compute_ibs(100.0, 100.0, 100.0) is None  # high == low


def test_default_universe_is_index_etfs():
    strat = IBSReversionStrategy()
    assert set(strat.universe) == {"SPY", "QQQ", "IWM"}


@pytest.mark.asyncio
async def test_buys_when_sold_into_the_close():
    # 20 mid bars, then a weak close in the bottom fifth of the range.
    ohlc = _mid_bars("AAA", 20)
    ohlc.append((101.0, 101.0, 98.0, 98.3))  # IBS = 0.3/3 = 0.1 < 0.20
    bars = _series("AAA", ohlc)
    md = ReplayMarketData({"AAA": bars})
    md.set_cursor_by_date(bars[-1].ts.date())
    strat = IBSReversionStrategy(universe=["AAA"])
    props = await _emit(strat, _ctx(md))
    assert len(props) == 1
    p = props[0]
    assert p.side == "BUY"
    assert p.bracket.stop_price < p.bracket.entry_price < p.bracket.target_price


@pytest.mark.asyncio
async def test_no_signal_when_not_sold_into_close():
    # Last bar closes mid-range → IBS 0.5 → no trade.
    bars = _series("BBB", _mid_bars("BBB", 21))
    md = ReplayMarketData({"BBB": bars})
    md.set_cursor_by_date(bars[-1].ts.date())
    strat = IBSReversionStrategy(universe=["BBB"])
    assert await _emit(strat, _ctx(md)) == []


@pytest.mark.asyncio
async def test_skips_on_insufficient_history():
    ohlc = _mid_bars("CCC", 5)  # < atr_period + 1 (15)
    ohlc.append((101.0, 101.0, 98.0, 98.3))
    bars = _series("CCC", ohlc)
    md = ReplayMarketData({"CCC": bars})
    md.set_cursor_by_date(bars[-1].ts.date())
    strat = IBSReversionStrategy(universe=["CCC"])
    assert await _emit(strat, _ctx(md)) == []


@pytest.mark.asyncio
async def test_blacklisted_regime_blocks():
    ohlc = _mid_bars("DDD", 20)
    ohlc.append((101.0, 101.0, 98.0, 98.3))
    bars = _series("DDD", ohlc)
    md = ReplayMarketData({"DDD": bars})
    md.set_cursor_by_date(bars[-1].ts.date())
    strat = IBSReversionStrategy(universe=["DDD"])
    assert await _emit(strat, _ctx(md, regime="CRASH")) == []


@pytest.mark.asyncio
async def test_one_entry_per_symbol_per_day():
    ohlc = _mid_bars("EEE", 20)
    ohlc.append((101.0, 101.0, 98.0, 98.3))
    bars = _series("EEE", ohlc)
    md = ReplayMarketData({"EEE": bars})
    md.set_cursor_by_date(bars[-1].ts.date())
    strat = IBSReversionStrategy(universe=["EEE"])
    ctx = _ctx(md)
    assert len(await _emit(strat, ctx)) == 1
    assert await _emit(strat, ctx) == []  # second tick same day → no re-entry


@pytest.mark.asyncio
async def test_backtestable_via_bar_replay_harness():
    """End-to-end: repeated weak-close dips across a daily series produce
    multiple simulated round-trips through the P.60.B engine."""
    ohlc: list[tuple[float, float, float, float]] = _mid_bars("GGG", 16)
    for _ in range(6):
        # weak close (IBS ~0.1) → BUY, then a bounce, then mid days to let the
        # 2-day max-hold close the position before the next dip.
        ohlc.append((101.0, 101.0, 98.0, 98.2))   # trigger
        ohlc.append((99.0, 102.0, 98.5, 101.5))   # bounce toward target
        ohlc.append((101.0, 101.5, 100.0, 100.5))
        ohlc.append((100.0, 101.0, 99.0, 100.0))  # mid
    bars = _series("GGG", ohlc)
    strat = IBSReversionStrategy(universe=["GGG"])
    trades = await BarReplayBacktest(
        strategy=strat, daily_bars={"GGG": bars}, capital=100_000
    ).run()
    assert len(trades) >= 3
    for tr in trades:
        assert tr.reason in ("STOP", "TARGET", "MAX_HOLD", "EOD_FORCE")
        # net ≈ gross − cost, within per-leg rounding.
        assert tr.net_pnl == pytest.approx(tr.gross_pnl - tr.cost_dollars, abs=0.02)
