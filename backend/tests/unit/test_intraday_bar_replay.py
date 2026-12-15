"""P.70.D — the intraday 5-minute replay harness runs + applies the honesty
gates (thin data → INSUFFICIENT_SAMPLE, the honest keyless outcome)."""
from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.modules.market_data.models import Bar
from app.modules.strategies.bar_replay import (
    EDGE_DETECTED,
    INSUFFICIENT_SAMPLE,
    ReplayTrade,
)
from app.modules.strategies.base import BracketSpec, SizeHint, TradeProposal
from app.modules.strategies.intraday_bar_replay import (
    IntradayBarReplayBacktest,
    IntradayReplayMarketData,
    evaluate_intraday,
)
from app.modules.strategies.orb_breakout import ORBBreakoutStrategy

ET = ZoneInfo("America/New_York")


def _bar(sym: str, et_hh: int, et_mm: int, *, o, h, l, c, v=1000.0, day=26) -> Bar:
    ts = datetime(2026, 5, day, et_hh, et_mm, tzinfo=ET).astimezone(ZoneInfo("UTC"))
    return Bar(symbol=sym, timeframe="5Min", ts=ts, open=o, high=h, low=l, close=c, volume=v)


def _series(sym: str) -> list[Bar]:
    # A simple intraday session: OR window (9:30–10:00 ET) then a few bars.
    out = []
    px = 100.0
    for hh, mm in [(9, 30), (9, 35), (9, 40), (9, 45), (9, 50), (9, 55), (10, 0)]:
        out.append(_bar(sym, hh, mm, o=px, h=px + 0.5, l=px - 0.5, c=px))
    for hh, mm in [(10, 5), (10, 10), (10, 15)]:
        px += 0.4
        out.append(_bar(sym, hh, mm, o=px - 0.2, h=px + 0.3, l=px - 0.3, c=px))
    return out


# ─────────────────── IntradayReplayMarketData ───────────────────


def test_md_cursor_and_getters():
    bars = _series("AAA")
    md = IntradayReplayMarketData({"AAA": bars})
    md.set_cursor_to(bars[3].ts)
    assert md.last_bar("AAA") is bars[3]
    assert len(md.recent_bars("AAA", 2)) == 2
    # today_bars returns only the current ET day's bars up to the cursor.
    assert len(md.today_bars("AAA")) == 4
    assert md.atr("AAA") is not None


# ─────────────────── deterministic fill loop ───────────────────


class _OneShotStrategy:
    id = "ONESHOT"

    def __init__(self) -> None:
        self._fired = False

    async def emit_proposals(self, ctx) -> AsyncIterator[TradeProposal]:
        if self._fired:
            return
        self._fired = True
        yield TradeProposal(
            strategy_id=self.id, tenant_id="default", symbol="AAA", side="BUY",
            size_hint=SizeHint.by_equity_pct(0.005),
            bracket=BracketSpec(entry_price=100.0, stop_price=98.0, target_price=100.8),
            rationale="t", confidence=0.6,
        )


@pytest.mark.asyncio
async def test_harness_fills_a_bracket():
    bars = _series("AAA")  # rises to ~101.2 by 10:15 → target 100.8 is hit
    bt = IntradayBarReplayBacktest(strategy=_OneShotStrategy(), bars={"AAA": bars})
    trades = await bt.run()
    assert len(trades) == 1
    assert trades[0].reason == "TARGET"
    assert trades[0].net_pnl != 0.0


# ─────────────────── ORB over a 5-min fixture (no crash + verdict) ───────────────────


@pytest.mark.asyncio
async def test_orb_runs_over_intraday_fixture():
    bars = _series("AAPL")
    bt = IntradayBarReplayBacktest(
        strategy=ORBBreakoutStrategy(universe=["AAPL"]), bars={"AAPL": bars}, regime="BULL",
    )
    trades = await bt.run()  # must not raise
    res = evaluate_intraday(trades)
    # A handful of bars can never clear the 20-trade bar → honest INSUFFICIENT.
    assert res.verdict == INSUFFICIENT_SAMPLE
    assert res.n_trades == len(trades)


# ─────────────────── honesty gates ───────────────────


def _t(net: float) -> ReplayTrade:
    return ReplayTrade(
        date="2026-05-26", symbol="AAA", side="BUY", entry_price=100.0,
        exit_price=100.0 + net / 10, qty=10, gross_pnl=net + 2, cost_dollars=2.0,
        net_pnl=net, holding_minutes=30, reason="TARGET",
    )


def test_evaluate_thin_sample_is_insufficient():
    assert evaluate_intraday([]).verdict == INSUFFICIENT_SAMPLE
    assert evaluate_intraday([_t(5.0)] * 10).verdict == INSUFFICIENT_SAMPLE


def test_evaluate_simulated_dataset_not_edge():
    # bar_source != "real" can never be EDGE_DETECTED even with many trades.
    trades = [_t(5.0 if i % 3 else -3.0) for i in range(40)]
    assert evaluate_intraday(trades, bar_source="simulated").verdict != EDGE_DETECTED
