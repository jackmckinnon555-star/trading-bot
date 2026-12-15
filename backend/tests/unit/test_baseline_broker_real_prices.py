"""P.73 — the baseline shadow broker marks open virtual orders to REAL
market prices (was a Gaussian random walk that made every virtual P&L
noise the conviction gate then graduated strategies to real capital off).

Also covers the max-hold plumbing (TIME_MAX_HOLD was dead code because
BracketRequest lacked the field) and the exit-reason passthrough.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.modules.market_data.baseline_broker import BaselineBroker
from app.modules.market_data.models import BracketRequest, Fill


class _FakeMD:
    """Minimal MarketData facade: serves a 5-min last_bar close per symbol."""

    def __init__(self, closes: dict[str, float]):
        self._closes = closes
        self.daily: dict[str, float] = {}

    def last_bar(self, symbol: str, *, timeframe: str = "5Min"):
        c = self._closes.get(symbol.upper())
        return SimpleNamespace(close=c) if c is not None else None

    def daily_bars_cached(self, symbol: str, n: int = 2):
        c = self.daily.get(symbol.upper())
        return [SimpleNamespace(close=c)] if c is not None else []


async def _collect_fills(bb: BaselineBroker) -> list[Fill]:
    fills: list[Fill] = []

    async def cb(book_id: int, fill: Fill) -> None:
        fills.append(fill)

    bb.on_fill(cb)
    return fills


def _bracket(sym: str, side: str, tp: float, stop: float, **kw) -> BracketRequest:
    return BracketRequest(
        symbol=sym, side=side, qty=10, entry_type="market",
        limit_price=None, take_profit_price=tp, stop_price=stop,
        stop_limit_price=None, **kw,
    )


@pytest.mark.asyncio
async def test_marks_to_real_5min_close_and_hits_target():
    md = _FakeMD({"AAPL": 150.0})
    bb = BaselineBroker(slippage_bps=0.0, market_data=md)
    fills = await _collect_fills(bb)
    bb.register_book(book_id=1, strategy_id="X")
    # entry seeded at 150 (the runner seeds last_price=entry before submit)
    bb._books[1].last_price["AAPL"] = 150.0
    await bb.submit_bracket(
        book_id=1, req=_bracket("AAPL", "BUY", tp=155.0, stop=145.0),
        strategy_id="X",
    )
    # Real price rises to 156 → target hit on the next tick.
    md._closes["AAPL"] = 156.0
    await bb.tick()
    exits = [f for f in fills if f.leg != "entry"]
    assert len(exits) == 1
    assert exits[0].reason == "TARGET"
    assert exits[0].price == pytest.approx(156.0)


@pytest.mark.asyncio
async def test_no_real_price_leaves_order_open_no_fabricated_close():
    # market_data returns nothing → the order must NOT close on stop/target
    # (no data → no fabricated exit). Only max-hold could close it.
    md = _FakeMD({})
    bb = BaselineBroker(slippage_bps=0.0, market_data=md)
    fills = await _collect_fills(bb)
    bb.register_book(book_id=1, strategy_id="X")
    bb._books[1].last_price["AAPL"] = 150.0
    await bb.submit_bracket(
        book_id=1, req=_bracket("AAPL", "BUY", tp=155.0, stop=145.0),
        strategy_id="X",
    )
    for _ in range(5):
        await bb.tick()
    exits = [f for f in fills if f.leg != "entry"]
    assert exits == []  # stayed open — no random-walk exit


@pytest.mark.asyncio
async def test_daily_close_fallback_when_no_intraday():
    md = _FakeMD({})            # no 5-min bar
    md.daily["SPY"] = 651.0     # only a daily close
    bb = BaselineBroker(slippage_bps=0.0, market_data=md)
    fills = await _collect_fills(bb)
    bb.register_book(book_id=1, strategy_id="X")
    bb._books[1].last_price["SPY"] = 700.0
    await bb.submit_bracket(
        book_id=1, req=_bracket("SPY", "BUY", tp=750.0, stop=680.0),
        strategy_id="X",
    )
    await bb.tick()
    exits = [f for f in fills if f.leg != "entry"]
    assert len(exits) == 1 and exits[0].reason == "STOP"
    assert exits[0].price == pytest.approx(651.0)  # the real gapped close


@pytest.mark.asyncio
async def test_max_hold_closes_at_last_real_mark():
    md = _FakeMD({"QQQ": 500.0})
    bb = BaselineBroker(slippage_bps=0.0, market_data=md)
    fills = await _collect_fills(bb)
    bb.register_book(book_id=1, strategy_id="X")
    bb._books[1].last_price["QQQ"] = 500.0
    await bb.submit_bracket(
        book_id=1,
        req=_bracket("QQQ", "BUY", tp=999.0, stop=1.0, max_hold_seconds=60),
        strategy_id="X",
    )
    # Backdate the order past its 60s horizon (no stop/target hit); the
    # max-hold branch must then close it at the latest real mark.
    for o in bb._books[1].orders.values():
        o.submitted_at = datetime.now(UTC) - timedelta(seconds=120)
    md._closes["QQQ"] = 501.0
    await bb.tick()
    exits = [f for f in fills if f.leg != "entry"]
    assert len(exits) == 1
    assert exits[0].reason == "TIME_MAX_HOLD"
    assert exits[0].price == pytest.approx(501.0)


@pytest.mark.asyncio
async def test_no_market_data_never_fabricates():
    # Broker built with market_data=None (some unit paths) must not crash
    # and must not fabricate exits.
    bb = BaselineBroker(slippage_bps=0.0)
    fills = await _collect_fills(bb)
    bb.register_book(book_id=1, strategy_id="X")
    bb._books[1].last_price["AAPL"] = 150.0
    await bb.submit_bracket(
        book_id=1, req=_bracket("AAPL", "BUY", tp=155.0, stop=145.0),
        strategy_id="X",
    )
    await bb.tick()
    assert [f for f in fills if f.leg != "entry"] == []
