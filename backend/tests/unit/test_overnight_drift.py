"""P.60.E — OVERNIGHT_DRIFT close-to-open anomaly strategy.

Gate behaviour + the direct close->open backtest (`overnight_returns`).
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.modules.market_data.models import Bar
from app.modules.strategies.overnight_drift import (
    OvernightDriftStrategy,
    overnight_returns,
)


def _bar(symbol, ts, *, close, open_=None):
    o = open_ if open_ is not None else close
    return Bar(symbol=symbol, timeframe="1D", ts=ts, open=o,
               high=max(o, close) * 1.005, low=min(o, close) * 0.995,
               close=close, volume=1_000_000)


class _MD:
    def __init__(self, last_close: float):
        self._c = last_close

    def last_bar(self, symbol, *, timeframe="5Min"):
        return _bar(symbol, datetime(2024, 6, 18, tzinfo=UTC), close=self._c)

    async def update_subscriptions(self, syms):
        return None


def _ctx(md, *, regime="BULL", hhmm=(19, 50)):
    # 19:50 UTC == 15:50 ET (EDT) — inside the 15:45-15:58 ET close window.
    now = datetime(2024, 6, 18, hhmm[0], hhmm[1], tzinfo=UTC)  # Tuesday
    return SimpleNamespace(
        tenant_id="default", now=now, equity=100_000, open_positions={},
        regime=regime, market_data=md, anthropic=None, finnhub=None,
    )


async def _emit(strat, ctx):
    return [p async for p in strat.emit_proposals(ctx)]


@pytest.mark.asyncio
async def test_buys_each_etf_near_close():
    strat = OvernightDriftStrategy(universe=["SPY", "QQQ"])
    props = await _emit(strat, _ctx(_MD(500.0)))
    assert {p.symbol for p in props} == {"SPY", "QQQ"}
    for p in props:
        assert p.side == "BUY"
        # crash stop below entry; far target above.
        assert p.bracket.stop_price < p.bracket.entry_price < p.bracket.target_price


@pytest.mark.asyncio
async def test_skips_outside_close_window():
    strat = OvernightDriftStrategy(universe=["SPY"])
    # 14:00 UTC == 10:00 ET — far from the close window.
    assert await _emit(strat, _ctx(_MD(500.0), hhmm=(14, 0))) == []


@pytest.mark.asyncio
async def test_skips_risk_off_regime():
    strat = OvernightDriftStrategy(universe=["SPY"])
    assert await _emit(strat, _ctx(_MD(500.0), regime="RISK_OFF")) == []


@pytest.mark.asyncio
async def test_avoidance_check_blocks_event_eve():
    strat = OvernightDriftStrategy(
        universe=["SPY"], avoidance_check=lambda now: True  # always "event eve"
    )
    assert await _emit(strat, _ctx(_MD(500.0))) == []


@pytest.mark.asyncio
async def test_one_position_per_symbol_per_night():
    strat = OvernightDriftStrategy(universe=["SPY"])
    ctx = _ctx(_MD(500.0))
    assert len(await _emit(strat, ctx)) == 1
    assert await _emit(strat, ctx) == []  # already held tonight


def test_overnight_returns_direct_backtest():
    # close[t] -> open[t+1] with a positive overnight drift.
    sym = "SPY"
    start = datetime(2024, 1, 2, tzinfo=UTC)
    bars = []
    close = 400.0
    for i in range(30):
        nxt_open = close * 1.002  # +0.2% overnight drift
        bars.append(_bar(sym, start + timedelta(days=i), close=close, open_=close))
        close = nxt_open * 1.001  # mild intraday too
    rets = overnight_returns(bars, crash_stop_pct=0.03)
    assert len(rets) == len(bars) - 1
    assert sum(rets) / len(rets) > 0  # positive mean overnight return


def test_overnight_returns_crash_stop_floors_loss():
    sym = "SPY"
    start = datetime(2024, 1, 2, tzinfo=UTC)
    # Day 0 close 100, day 1 GAPS down to 80 (-20%) → floored at -3%.
    bars = [
        _bar(sym, start, close=100.0, open_=100.0),
        _bar(sym, start + timedelta(days=1), close=80.0, open_=80.0),
    ]
    rets = overnight_returns(bars, crash_stop_pct=0.03)
    assert rets == [pytest.approx(-0.03)]
