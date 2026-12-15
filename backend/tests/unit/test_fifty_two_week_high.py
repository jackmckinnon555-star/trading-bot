"""P.73.E / p46.1 — FIFTY_TWO_WEEK_HIGH near-52-week-high momentum.

George & Hwang (2004): a stock's NEARNESS to its 52-week high predicts
future returns. Implemented as a DAILY per-symbol entry (long-only, uptrend
+ proximity gate). Gate behaviour + an end-to-end bar-replay backtest.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.modules.market_data.models import Bar
from app.modules.strategies.bar_replay import BarReplayBacktest, ReplayMarketData
from app.modules.strategies.fifty_two_week_high import FiftyTwoWeekHighStrategy


def _daily_bars(symbol: str, closes: list[float]) -> list[Bar]:
    start = datetime(2022, 1, 3, tzinfo=UTC)  # Monday
    out = []
    d = start
    for c in closes:
        while d.weekday() >= 5:
            d += timedelta(days=1)
        out.append(Bar(symbol=symbol, timeframe="1D", ts=d, open=c,
                        high=c * 1.01, low=c * 0.99, close=c, volume=1_000_000))
        d += timedelta(days=1)
    return out


def _uptrend_to_high(symbol: str, n: int = 270) -> list[Bar]:
    # Steady uptrend → the last close is at (or just under) the 52-week high
    # AND well above the SMA-50.
    return _daily_bars(symbol, [100.0 + i * 0.2 for i in range(n)])


def test_absent_universe_falls_back_to_config_default_not_empty():
    """P.75 (C3) — constructing without a universe must NOT self-block with an
    empty list (the registry always passes one; this guards direct/test
    construction). Mirrors IBSReversionStrategy's config.universe fallback."""
    s = FiftyTwoWeekHighStrategy()  # no universe arg
    assert s.universe, "universe must not be empty when none is passed"
    assert set(s.universe) == set(s.config.universe)
    # An explicitly-passed universe still wins.
    s2 = FiftyTwoWeekHighStrategy(universe=["AAPL", "MSFT"])
    assert s2.universe == ["AAPL", "MSFT"]


def _ctx(md, *, regime="BULL"):
    now = datetime(2024, 6, 18, 14, 30, tzinfo=UTC)  # a Tuesday, 10:30 ET
    return SimpleNamespace(
        tenant_id="default", now=now, equity=100_000, open_positions={},
        regime=regime, market_data=md, anthropic=None, finnhub=None,
        engine_state_repo=None, audit_logger=None,
    )


async def _emit(strat, ctx):
    return [p async for p in strat.emit_proposals(ctx)]


@pytest.mark.asyncio
async def test_buys_near_52wk_high_in_uptrend():
    bars = _uptrend_to_high("AAA")
    md = ReplayMarketData({"AAA": bars})
    md.set_cursor_by_date(bars[-1].ts.date())
    strat = FiftyTwoWeekHighStrategy(universe=["AAA"])
    props = await _emit(strat, _ctx(md))
    assert len(props) == 1
    p = props[0]
    assert p.side == "BUY"
    assert p.bracket.stop_price < p.bracket.entry_price < p.bracket.target_price
    # asymmetric momentum bracket — reward target further than the stop.
    reward = p.bracket.target_price - p.bracket.entry_price
    risk = p.bracket.entry_price - p.bracket.stop_price
    assert reward > risk


@pytest.mark.asyncio
async def test_no_signal_when_far_below_high():
    # Rise to a high, then decline so proximity < 0.97 (and close < SMA50).
    closes = [100.0 + i * 0.2 for i in range(220)]  # peak ~143.8
    closes += [closes[-1] - i * 0.6 for i in range(1, 51)]  # decline ~30 pts
    bars = _daily_bars("BBB", closes)
    md = ReplayMarketData({"BBB": bars})
    md.set_cursor_by_date(bars[-1].ts.date())
    strat = FiftyTwoWeekHighStrategy(universe=["BBB"])
    assert await _emit(strat, _ctx(md)) == []


@pytest.mark.asyncio
async def test_skips_on_insufficient_history():
    bars = _daily_bars("CCC", [100.0 + i * 0.2 for i in range(200)])  # < 252
    md = ReplayMarketData({"CCC": bars})
    md.set_cursor_by_date(bars[-1].ts.date())
    strat = FiftyTwoWeekHighStrategy(universe=["CCC"])
    assert await _emit(strat, _ctx(md)) == []


@pytest.mark.asyncio
async def test_blacklisted_regime_blocks():
    bars = _uptrend_to_high("DDD")
    md = ReplayMarketData({"DDD": bars})
    md.set_cursor_by_date(bars[-1].ts.date())
    strat = FiftyTwoWeekHighStrategy(universe=["DDD"])
    assert await _emit(strat, _ctx(md, regime="RISK_OFF")) == []


@pytest.mark.asyncio
async def test_one_entry_per_symbol_per_day():
    bars = _uptrend_to_high("EEE")
    md = ReplayMarketData({"EEE": bars})
    md.set_cursor_by_date(bars[-1].ts.date())
    strat = FiftyTwoWeekHighStrategy(universe=["EEE"])
    ctx = _ctx(md)
    assert len(await _emit(strat, ctx)) == 1
    assert await _emit(strat, ctx) == []  # second tick same day → no re-entry


@pytest.mark.asyncio
async def test_backtestable_via_bar_replay_harness():
    """End-to-end: a long uptrend near-52-week-high produces multiple
    simulated round-trips through the P.60.B engine (max-hold 20d means the
    long series yields several sequential entries)."""
    bars = _daily_bars("GGG", [100.0 + i * 0.2 for i in range(360)])
    strat = FiftyTwoWeekHighStrategy(universe=["GGG"])
    trades = await BarReplayBacktest(
        strategy=strat, daily_bars={"GGG": bars}, capital=100_000
    ).run()
    assert len(trades) >= 3
    for tr in trades:
        assert tr.reason in ("STOP", "TARGET", "MAX_HOLD", "EOD_FORCE")
        assert tr.net_pnl == pytest.approx(tr.gross_pnl - tr.cost_dollars, abs=0.02)
