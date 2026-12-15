"""P.60.E — ETF_ROTATION monthly sector relative-strength rotation."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.modules.market_data.models import Bar
from app.modules.strategies.bar_replay import BarReplayBacktest, ReplayMarketData
from app.modules.strategies.etf_rotation import ETFRotationStrategy


def _daily_bars(symbol: str, closes: list[float], *, start=None) -> list[Bar]:
    d = start or datetime(2023, 1, 2, tzinfo=UTC)
    out = []
    for c in closes:
        while d.weekday() >= 5:
            d += timedelta(days=1)
        out.append(Bar(symbol=symbol, timeframe="1D", ts=d, open=c,
                        high=c * 1.01, low=c * 0.99, close=c, volume=1_000_000))
        d += timedelta(days=1)
    return out


def _ramp(slope: float, n: int = 80, base: float = 100.0) -> list[float]:
    return [base + slope * i for i in range(n)]


def _ctx(md, *, regime="BULL"):
    now = datetime(2024, 6, 18, 14, 30, tzinfo=UTC)  # 10:30 ET weekday
    return SimpleNamespace(
        tenant_id="default", now=now, equity=100_000, open_positions={},
        regime=regime, market_data=md, anthropic=None, finnhub=None,
    )


async def _emit(strat, ctx):
    return [p async for p in strat.emit_proposals(ctx)]


def _md(series: dict[str, list[float]]) -> ReplayMarketData:
    bars = {s: _daily_bars(s, c) for s, c in series.items()}
    md = ReplayMarketData(bars)
    last = max(b.ts.date() for bb in bars.values() for b in bb)
    md.set_cursor_by_date(last)
    return md


@pytest.mark.asyncio
async def test_buys_positive_momentum_winners_and_filters_losers():
    md = _md({"AAA": _ramp(0.5), "BBB": _ramp(0.2), "CCC": _ramp(-0.3)})
    strat = ETFRotationStrategy(universe=["AAA", "BBB", "CCC"])
    props = await _emit(strat, _ctx(md))
    bought = {p.symbol for p in props}
    assert "AAA" in bought and "BBB" in bought  # positive 3-mo return
    assert "CCC" not in bought                   # absolute-momentum filter cut it


@pytest.mark.asyncio
async def test_rebalances_only_once_per_month():
    md = _md({"AAA": _ramp(0.5), "BBB": _ramp(0.2)})
    strat = ETFRotationStrategy(universe=["AAA", "BBB"])
    ctx = _ctx(md)
    assert len(await _emit(strat, ctx)) >= 1
    assert await _emit(strat, ctx) == []  # same month → no re-rebalance


@pytest.mark.asyncio
async def test_stays_in_cash_when_all_negative():
    md = _md({"AAA": _ramp(-0.2), "BBB": _ramp(-0.5)})
    strat = ETFRotationStrategy(universe=["AAA", "BBB"])
    assert await _emit(strat, _ctx(md)) == []


@pytest.mark.asyncio
async def test_does_not_rebuy_held_winner():
    md = _md({"AAA": _ramp(0.5), "BBB": _ramp(0.2)})
    strat = ETFRotationStrategy(universe=["AAA", "BBB"])
    ctx = _ctx(md)
    ctx.open_positions = {"AAA": object()}  # already holding AAA
    props = await _emit(strat, ctx)
    assert "AAA" not in {p.symbol for p in props}
    assert "BBB" in {p.symbol for p in props}


@pytest.mark.asyncio
async def test_backtestable_via_bar_replay_harness():
    # Two sectors with leadership that flips every ~2 months → monthly
    # rotation produces multiple round-trips through the harness.
    a, b = [], []
    base_a, base_b = 100.0, 100.0
    for cycle in range(6):
        up, down = (0.6, -0.1) if cycle % 2 == 0 else (-0.1, 0.6)
        for j in range(42):
            base_a += up
            base_b += down
            a.append(base_a)
            b.append(base_b)
    bars = {"AAA": _daily_bars("AAA", a), "BBB": _daily_bars("BBB", b)}
    strat = ETFRotationStrategy(universe=["AAA", "BBB"])
    trades = await BarReplayBacktest(
        strategy=strat, daily_bars=bars, capital=100_000
    ).run()
    assert len(trades) >= 2
    for tr in trades:
        assert tr.reason in ("STOP", "TARGET", "MAX_HOLD", "EOD_FORCE")
