"""P.60.E — RSI2_REVERSION daily mean-reversion strategy.

Gate behaviour + an end-to-end bar-replay backtest (proving the strategy
is honestly backtestable on daily bars via the P.60.B harness).
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.modules.market_data.models import Bar
from app.modules.strategies.bar_replay import BarReplayBacktest, ReplayMarketData
from app.modules.strategies.rsi2_reversion import (
    RSI2ReversionStrategy,
    _wilder_rsi,
)


def _daily_bars(symbol: str, closes: list[float]) -> list[Bar]:
    start = datetime(2023, 1, 2, tzinfo=UTC)  # Monday
    out = []
    d = start
    for i, c in enumerate(closes):
        while d.weekday() >= 5:
            d += timedelta(days=1)
        out.append(Bar(symbol=symbol, timeframe="1D", ts=d, open=c,
                        high=c * 1.01, low=c * 0.99, close=c, volume=1_000_000))
        d += timedelta(days=1)
    return out


def _oversold_uptrend(symbol: str) -> list[Bar]:
    # Long uptrend (close > SMA200), then a sharp 2-day pullback → RSI-2 << 5.
    closes = [100.0 + i * 0.25 for i in range(199)]  # 100 -> ~149.5
    closes += [145.0, 138.0]
    return _daily_bars(symbol, closes)


def _overbought_downtrend(symbol: str) -> list[Bar]:
    closes = [150.0 - i * 0.25 for i in range(199)]  # 150 -> ~100.5
    closes += [105.0, 112.0]
    return _daily_bars(symbol, closes)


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


def test_rsi2_indicator_extremes():
    # Pure down series → RSI near 0; pure up series → RSI near 100.
    assert _wilder_rsi([100, 99, 98, 97, 96], 2) < 5
    assert _wilder_rsi([96, 97, 98, 99, 100], 2) > 95
    assert _wilder_rsi([100], 2) is None


@pytest.mark.asyncio
async def test_buys_oversold_in_uptrend():
    bars = _oversold_uptrend("AAA")
    md = ReplayMarketData({"AAA": bars})
    md.set_cursor_by_date(bars[-1].ts.date())
    strat = RSI2ReversionStrategy(universe=["AAA"])
    props = await _emit(strat, _ctx(md))
    assert len(props) == 1
    p = props[0]
    assert p.side == "BUY"
    assert p.bracket.stop_price < p.bracket.entry_price < p.bracket.target_price


@pytest.mark.asyncio
async def test_shorts_overbought_in_downtrend_when_short_enabled():
    # P.61 — the short leg is OFF by default; opt in via enable_short to test it.
    from app.modules.strategies.rsi2_reversion import RSI2ReversionConfig

    bars = _overbought_downtrend("BBB")
    md = ReplayMarketData({"BBB": bars})
    md.set_cursor_by_date(bars[-1].ts.date())
    strat = RSI2ReversionStrategy(
        universe=["BBB"], config=RSI2ReversionConfig(enable_short=True)
    )
    props = await _emit(strat, _ctx(md))
    assert len(props) == 1
    assert props[0].side == "SELL"
    assert props[0].bracket.stop_price > props[0].bracket.entry_price > props[0].bracket.target_price


@pytest.mark.asyncio
async def test_long_only_by_default_skips_overbought_downtrend():
    # P.61 — default is long-only: an overbought-in-downtrend setup that WOULD
    # short emits nothing (the structurally-unpaid short leg is disabled).
    bars = _overbought_downtrend("BBB")
    md = ReplayMarketData({"BBB": bars})
    md.set_cursor_by_date(bars[-1].ts.date())
    strat = RSI2ReversionStrategy(universe=["BBB"])  # default enable_short=False
    props = await _emit(strat, _ctx(md))
    assert props == []


@pytest.mark.asyncio
async def test_no_signal_when_rsi_not_extreme():
    # Mild uptrend, no recent pullback → RSI mid-range → no trade.
    bars = _daily_bars("CCC", [100.0 + i * 0.1 for i in range(205)])
    md = ReplayMarketData({"CCC": bars})
    md.set_cursor_by_date(bars[-1].ts.date())
    strat = RSI2ReversionStrategy(universe=["CCC"])
    assert await _emit(strat, _ctx(md)) == []


@pytest.mark.asyncio
async def test_skips_on_insufficient_history():
    bars = _daily_bars("DDD", [100.0 + i for i in range(50)])  # < 200
    md = ReplayMarketData({"DDD": bars})
    md.set_cursor_by_date(bars[-1].ts.date())
    strat = RSI2ReversionStrategy(universe=["DDD"])
    assert await _emit(strat, _ctx(md)) == []


@pytest.mark.asyncio
async def test_blacklisted_regime_blocks():
    bars = _oversold_uptrend("EEE")
    md = ReplayMarketData({"EEE": bars})
    md.set_cursor_by_date(bars[-1].ts.date())
    strat = RSI2ReversionStrategy(universe=["EEE"])
    assert await _emit(strat, _ctx(md, regime="RISK_OFF")) == []


@pytest.mark.asyncio
async def test_one_entry_per_symbol_per_day():
    bars = _oversold_uptrend("FFF")
    md = ReplayMarketData({"FFF": bars})
    md.set_cursor_by_date(bars[-1].ts.date())
    strat = RSI2ReversionStrategy(universe=["FFF"])
    ctx = _ctx(md)
    assert len(await _emit(strat, ctx)) == 1
    assert await _emit(strat, ctx) == []  # second tick same day → no re-entry


@pytest.mark.asyncio
async def test_backtestable_via_bar_replay_harness():
    """End-to-end: the strategy produces simulated round-trips over a
    multi-cycle daily series through the P.60.B engine (proving it can
    earn an honest backtest_sharpe)."""
    # Build a long series with repeated oversold dips in an uptrend so the
    # strategy fires multiple times across the replay.
    closes = []
    base = 100.0
    for cycle in range(8):
        base += 6.0
        closes += [base + j * 0.4 for j in range(28)]  # uptrend leg
        closes += [closes[-1] - 5.0, closes[-1] - 9.0]  # sharp 2-day dip
        closes += [closes[-1] + 4.0, closes[-1] + 5.0]  # recovery toward mean
    # Pad the front so SMA-200 has history before the first dip.
    closes = [90.0 + i * 0.05 for i in range(210)] + closes
    bars = _daily_bars("GGG", closes)
    strat = RSI2ReversionStrategy(universe=["GGG"])
    trades = await BarReplayBacktest(
        strategy=strat, daily_bars={"GGG": bars}, capital=100_000
    ).run()
    assert len(trades) >= 3  # fired + closed multiple round-trips
    for tr in trades:
        assert tr.reason in ("STOP", "TARGET", "MAX_HOLD", "EOD_FORCE")
        assert tr.net_pnl == pytest.approx(tr.gross_pnl - tr.cost_dollars)
