"""P.60.E — CROSS_ASSET_DUAL_MOM + LOW_VOL_FACTOR (the two monthly
defensive rank-and-hold strategies)."""
from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.modules.market_data.models import Bar
from app.modules.strategies.bar_replay import BarReplayBacktest, ReplayMarketData
from app.modules.strategies.cross_asset_dual_mom import (
    CrossAssetDualMomStrategy,
)
from app.modules.strategies.low_vol_factor import (
    LowVolFactorStrategy,
    _realized_vol,
)


def _bars(symbol: str, closes: list[float]) -> list[Bar]:
    d = datetime(2022, 1, 3, tzinfo=UTC)
    out = []
    for c in closes:
        while d.weekday() >= 5:
            d += timedelta(days=1)
        out.append(Bar(symbol=symbol, timeframe="1D", ts=d, open=c,
                        high=c * 1.01, low=c * 0.99, close=c, volume=1_000_000))
        d += timedelta(days=1)
    return out


def _md(series: dict[str, list[float]]) -> ReplayMarketData:
    bb = {s: _bars(s, c) for s, c in series.items()}
    md = ReplayMarketData(bb)
    md.set_cursor_by_date(max(b.ts.date() for v in bb.values() for b in v))
    return md


def _ctx(md, *, regime="BULL"):
    now = datetime(2024, 6, 18, 14, 30, tzinfo=UTC)  # 10:30 ET weekday
    return SimpleNamespace(
        tenant_id="default", now=now, equity=100_000, open_positions={},
        regime=regime, market_data=md, anthropic=None, finnhub=None,
    )


async def _emit(strat, ctx):
    return [p async for p in strat.emit_proposals(ctx)]


# ─────────────────────────── CROSS_ASSET_DUAL_MOM ───────────────────────────


@pytest.mark.asyncio
async def test_dual_mom_holds_best_equity_when_momentum_positive():
    # SPY strong up, EFA mild up, TLT flat → 12-mo equity momentum positive
    # → hold the best equity (SPY), NOT bonds.
    md = _md({
        "SPY": [100 + i * 0.2 for i in range(270)],   # strong uptrend
        "EFA": [100 + i * 0.05 for i in range(270)],
        "TLT": [100.0] * 270,
    })
    strat = CrossAssetDualMomStrategy()
    props = await _emit(strat, _ctx(md))
    assert len(props) == 1
    assert props[0].symbol == "SPY"
    assert props[0].extra["is_defensive"] is False


@pytest.mark.asyncio
async def test_dual_mom_rotates_to_bonds_when_equity_momentum_negative():
    # Both equities DOWN over 12 months → rotate to the safe asset (TLT).
    md = _md({
        "SPY": [200 - i * 0.2 for i in range(270)],   # downtrend
        "EFA": [200 - i * 0.3 for i in range(270)],
        "TLT": [100 + i * 0.05 for i in range(270)],
    })
    strat = CrossAssetDualMomStrategy()
    props = await _emit(strat, _ctx(md))
    assert len(props) == 1
    assert props[0].symbol == "TLT"
    assert props[0].extra["is_defensive"] is True


@pytest.mark.asyncio
async def test_dual_mom_rebalances_once_per_month():
    md = _md({
        "SPY": [100 + i * 0.2 for i in range(270)],
        "EFA": [100 + i * 0.05 for i in range(270)],
        "TLT": [100.0] * 270,
    })
    strat = CrossAssetDualMomStrategy()
    ctx = _ctx(md)
    assert len(await _emit(strat, ctx)) == 1
    assert await _emit(strat, ctx) == []


# ─────────────────────────── LOW_VOL_FACTOR ───────────────────────────


def test_realized_vol_orders_correctly():
    smooth = [100 + i * 0.1 for i in range(70)]          # near-zero vol
    rng = random.Random(1)
    choppy = [100 + rng.gauss(0, 5) for _ in range(70)]  # high vol
    assert _realized_vol(smooth, 63) < _realized_vol(choppy, 63)


@pytest.mark.asyncio
async def test_low_vol_buys_lowest_vol_uptrending_names():
    rng = random.Random(7)
    # AAA: smooth uptrend (low vol). BBB: choppy uptrend (high vol).
    # CCC: smooth but DOWN-trending (filtered out by the SMA gate).
    aaa = [100 + i * 0.15 for i in range(160)]
    bbb = [100 + i * 0.15 + rng.gauss(0, 4) for i in range(160)]
    ccc = [200 - i * 0.2 for i in range(160)]
    md = _md({"AAA": aaa, "BBB": bbb, "CCC": ccc})
    strat = LowVolFactorStrategy(universe=["AAA", "BBB", "CCC"],
                                 config=None)
    strat.config.top_k = 1
    props = await _emit(strat, _ctx(md))
    assert len(props) == 1
    assert props[0].symbol == "AAA"  # lowest-vol up-trending name


@pytest.mark.asyncio
async def test_low_vol_backtestable_via_harness():
    rng = random.Random(3)
    closes = []
    base = 100.0
    for _ in range(180):
        base *= 1.0 + 0.001 + rng.gauss(0, 0.004)  # gentle low-vol uptrend
        closes.append(base)
    bars = {"AAA": _bars("AAA", closes)}
    strat = LowVolFactorStrategy(universe=["AAA"])
    trades = await BarReplayBacktest(
        strategy=strat, daily_bars=bars, capital=100_000
    ).run()
    # At least one monthly buy that resolved (MAX_HOLD/TARGET/STOP/EOD).
    assert len(trades) >= 1
    for tr in trades:
        assert tr.reason in ("STOP", "TARGET", "MAX_HOLD", "EOD_FORCE")
