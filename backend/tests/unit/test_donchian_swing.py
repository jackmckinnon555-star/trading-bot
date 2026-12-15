"""P.60.E — DONCHIAN_SWING multi-day trend breakout.

Gate behaviour + an end-to-end bar-replay backtest.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.modules.market_data.models import Bar
from app.modules.strategies.bar_replay import BarReplayBacktest, ReplayMarketData
from app.modules.strategies.donchian_swing import DonchianSwingStrategy


def _daily_bars(symbol: str, closes: list[float]) -> list[Bar]:
    start = datetime(2023, 1, 2, tzinfo=UTC)
    out = []
    d = start
    for i, c in enumerate(closes):
        while d.weekday() >= 5:
            d += timedelta(days=1)
        out.append(Bar(symbol=symbol, timeframe="1D", ts=d, open=c,
                        high=c * 1.01, low=c * 0.99, close=c, volume=1_000_000))
        d += timedelta(days=1)
    return out


def _ctx(md, *, regime="BULL"):
    now = datetime(2024, 6, 18, 14, 30, tzinfo=UTC)  # 10:30 ET, inside window
    return SimpleNamespace(
        tenant_id="default", now=now, equity=100_000, open_positions={},
        regime=regime, market_data=md, anthropic=None, finnhub=None,
        engine_state_repo=None, audit_logger=None,
    )


async def _emit(strat, ctx):
    return [p async for p in strat.emit_proposals(ctx)]


@pytest.mark.asyncio
async def test_long_on_upside_channel_break_in_uptrend():
    # 70 rising bars then a fresh breakout high above the 20d channel.
    closes = [100.0 + i * 0.5 for i in range(70)]
    closes[-1] = closes[-2] + 5.0  # decisive new high
    bars = _daily_bars("AAA", closes)
    md = ReplayMarketData({"AAA": bars})
    md.set_cursor_by_date(bars[-1].ts.date())
    strat = DonchianSwingStrategy(universe=["AAA"])
    props = await _emit(strat, _ctx(md))
    assert len(props) == 1
    assert props[0].side == "BUY"
    assert props[0].bracket.stop_price < props[0].bracket.entry_price < props[0].bracket.target_price


@pytest.mark.asyncio
async def test_short_on_downside_channel_break_in_downtrend():
    closes = [150.0 - i * 0.5 for i in range(70)]
    closes[-1] = closes[-2] - 5.0  # decisive new low
    bars = _daily_bars("BBB", closes)
    md = ReplayMarketData({"BBB": bars})
    md.set_cursor_by_date(bars[-1].ts.date())
    strat = DonchianSwingStrategy(universe=["BBB"])
    props = await _emit(strat, _ctx(md))
    assert len(props) == 1
    assert props[0].side == "SELL"


@pytest.mark.asyncio
async def test_no_entry_inside_channel():
    # Oscillating inside a range → no breakout.
    closes = [100.0 + (i % 5) for i in range(70)]
    bars = _daily_bars("CCC", closes)
    md = ReplayMarketData({"CCC": bars})
    md.set_cursor_by_date(bars[-1].ts.date())
    strat = DonchianSwingStrategy(universe=["CCC"])
    assert await _emit(strat, _ctx(md)) == []


@pytest.mark.asyncio
async def test_no_long_against_sma_trend():
    # New 20d high but BELOW the SMA50 (down-trend) → counter-trend, skip.
    closes = [200.0 - i * 1.0 for i in range(60)]  # falling: close << SMA50
    closes[-1] = max(closes[-21:-1]) + 1.0  # 20d-high but still < SMA50
    bars = _daily_bars("DDD", closes)
    md = ReplayMarketData({"DDD": bars})
    md.set_cursor_by_date(bars[-1].ts.date())
    strat = DonchianSwingStrategy(universe=["DDD"])
    props = await _emit(strat, _ctx(md))
    assert all(p.side != "BUY" for p in props)


@pytest.mark.asyncio
async def test_skips_on_insufficient_history():
    bars = _daily_bars("EEE", [100.0 + i for i in range(30)])  # < 51
    md = ReplayMarketData({"EEE": bars})
    md.set_cursor_by_date(bars[-1].ts.date())
    strat = DonchianSwingStrategy(universe=["EEE"])
    assert await _emit(strat, _ctx(md)) == []


@pytest.mark.asyncio
async def test_backtestable_via_bar_replay_harness():
    """A trending series with periodic breakouts produces round-trips
    through the harness."""
    # Steep legs (+4/day, ~3-4% > the 1% high band) so price makes FRESH
    # channel highs repeatedly → repeated breakouts → multiple round-trips.
    closes = []
    base = 100.0
    for _ in range(6):
        closes += [base + j * 4.0 for j in range(30)]    # strong uptrend leg
        base = closes[-1] - 40.0                          # deep pullback
        closes += [base + j * 0.5 for j in range(12)]     # consolidation
        base = closes[-1]
    closes = [80.0 + i * 0.05 for i in range(60)] + closes
    bars = _daily_bars("GGG", closes)
    strat = DonchianSwingStrategy(universe=["GGG"])
    trades = await BarReplayBacktest(
        strategy=strat, daily_bars={"GGG": bars}, capital=100_000
    ).run()
    assert len(trades) >= 2
    for tr in trades:
        assert tr.reason in ("STOP", "TARGET", "MAX_HOLD", "EOD_FORCE")
