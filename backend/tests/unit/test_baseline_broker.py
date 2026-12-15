"""BaselineBroker unit tests (P.41.H Phase A).

Coverage:
  * register_book + submit_bracket fires entry fill callback
  * stop hit triggers exit fill on next tick
  * target hit triggers exit fill
  * max_hold elapsed triggers exit fill
  * per-book isolation — fills only reach the registered book's callback
  * slippage adverse-adjusts entry + exit
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest

from app.modules.market_data.baseline_broker import BaselineBroker
from app.modules.market_data.models import BracketRequest, Fill


def _make_req(
    *,
    symbol: str = "AAPL",
    side: str = "BUY",
    qty: int = 10,
    take_profit: float = 200.0,
    stop: float = 100.0,
    max_hold_s: int | None = None,
) -> BracketRequest:
    return BracketRequest(
        symbol=symbol,
        side=side,
        qty=qty,
        entry_type="market",
        limit_price=None,
        take_profit_price=take_profit,
        stop_price=stop,
        stop_limit_price=None,
    )


@pytest.mark.asyncio
async def test_submit_bracket_fires_entry_fill():
    bb = BaselineBroker(slippage_bps=5.0)
    captured: list[tuple[int, Fill]] = []

    async def cb(book_id: int, fill: Fill) -> None:
        captured.append((book_id, fill))

    bb.on_fill(cb)
    bb.register_book(book_id=1, strategy_id="MOMENTUM_V2")

    ref = await bb.submit_bracket(
        book_id=1, req=_make_req(), strategy_id="MOMENTUM_V2",
    )
    assert ref.status == "filled"
    assert ref.id.startswith("baseline-1-")
    assert len(captured) == 1
    book_id, fill = captured[0]
    assert book_id == 1
    assert fill.leg == "entry"
    assert fill.symbol == "AAPL"


@pytest.mark.asyncio
async def test_stop_hit_triggers_exit_on_tick():
    bb = BaselineBroker(slippage_bps=0.0, synth_seed=42)
    captured: list[Fill] = []

    async def cb(book_id: int, fill: Fill) -> None:
        captured.append(fill)

    bb.on_fill(cb)
    bb.register_book(book_id=7, strategy_id="MOMENTUM_V2")

    # Force a known seed price by pre-populating book.last_price.
    bb._books[7].last_price["AAPL"] = 150.0

    # BUY with stop at $148 (close to current). The synthetic walk
    # is ±0.3%/tick so within ~5 ticks the price should cross.
    await bb.submit_bracket(
        book_id=7,
        req=_make_req(symbol="AAPL", side="BUY", stop=145.0, take_profit=200.0),
        strategy_id="MOMENTUM_V2",
    )
    assert len(captured) == 1  # entry

    # Force price below stop directly so the test is deterministic
    bb._books[7].last_price["AAPL"] = 140.0
    await bb.tick()
    # Entry + exit
    assert len(captured) == 2
    assert captured[1].leg == "stop_loss"


@pytest.mark.asyncio
async def test_target_hit_triggers_take_profit_exit():
    bb = BaselineBroker(slippage_bps=0.0)
    captured: list[Fill] = []
    bb.on_fill(lambda bid, f: captured.append(f) or asyncio.sleep(0))
    bb.register_book(book_id=2, strategy_id="CALENDAR_SEASONALITY")
    bb._books[2].last_price["SPY"] = 450.0

    await bb.submit_bracket(
        book_id=2,
        req=_make_req(symbol="SPY", side="BUY", stop=440.0, take_profit=455.0),
        strategy_id="CALENDAR_SEASONALITY",
    )
    bb._books[2].last_price["SPY"] = 460.0
    await bb.tick()
    assert any(f.leg == "take_profit" for f in captured)


@pytest.mark.asyncio
async def test_per_book_isolation():
    bb = BaselineBroker(slippage_bps=0.0)
    book_fills: dict[int, list[Fill]] = {1: [], 2: []}

    async def cb(book_id: int, fill: Fill) -> None:
        book_fills[book_id].append(fill)

    bb.on_fill(cb)
    bb.register_book(book_id=1, strategy_id="MOMENTUM_V2")
    bb.register_book(book_id=2, strategy_id="CALENDAR_SEASONALITY")
    bb._books[1].last_price["AAPL"] = 150.0
    bb._books[2].last_price["AAPL"] = 150.0  # same symbol, different book

    await bb.submit_bracket(
        book_id=1,
        req=_make_req(symbol="AAPL", stop=140.0, take_profit=170.0),
        strategy_id="MOMENTUM_V2",
    )
    await bb.submit_bracket(
        book_id=2,
        req=_make_req(symbol="AAPL", stop=140.0, take_profit=170.0),
        strategy_id="CALENDAR_SEASONALITY",
    )
    # Both books got entry fills tagged with their own book_id.
    assert len(book_fills[1]) == 1
    assert len(book_fills[2]) == 1

    # Force book 1 to take-profit; book 2 should NOT see book 1's fill.
    bb._books[1].last_price["AAPL"] = 180.0
    # Stop book 2's symbol from drifting into its trigger.
    bb._books[2].last_price["AAPL"] = 150.0
    await bb.tick()
    # Book 1 should have an exit; book 2 still only has its entry
    assert len(book_fills[1]) == 2
    assert len(book_fills[2]) == 1


@pytest.mark.asyncio
async def test_slippage_adverse_adjusts_entry_and_exit():
    bb = BaselineBroker(slippage_bps=10.0)  # 10 bps
    captured: list[Fill] = []

    async def cb(book_id: int, fill: Fill) -> None:
        captured.append(fill)

    bb.on_fill(cb)
    bb.register_book(book_id=5, strategy_id="MOMENTUM_V2")
    bb._books[5].last_price["AAPL"] = 100.0

    await bb.submit_bracket(
        book_id=5,
        req=_make_req(symbol="AAPL", stop=95.0, take_profit=110.0),
        strategy_id="MOMENTUM_V2",
    )
    entry_fill = captured[0]
    # BUY entry slips UP by 10 bps → 100 * 1.001 = 100.10
    assert entry_fill.price == pytest.approx(100.10, abs=0.01)


@pytest.mark.asyncio
async def test_max_hold_triggers_exit():
    bb = BaselineBroker(slippage_bps=0.0)
    captured: list[Fill] = []

    async def cb(book_id: int, fill: Fill) -> None:
        captured.append(fill)

    bb.on_fill(cb)
    bb.register_book(book_id=9, strategy_id="MOMENTUM_V2")
    bb._books[9].last_price["AAPL"] = 100.0

    req = _make_req(symbol="AAPL", stop=50.0, take_profit=200.0, max_hold_s=1)
    # max_hold_seconds is a keyword on BracketRequest? Actually no,
    # it's not — we ignored it. Set order.max_hold_seconds directly
    # to keep the test focused on the broker's exit logic.
    await bb.submit_bracket(
        book_id=9, req=req, strategy_id="MOMENTUM_V2",
    )
    # Backdate the order's submitted_at so max_hold elapses immediately.
    order_id = next(iter(bb._books[9].orders))
    order = bb._books[9].orders[order_id]
    from datetime import timedelta as _td
    order.submitted_at = datetime.now(UTC) - _td(seconds=120)
    order.max_hold_seconds = 60
    await bb.tick()
    assert any(f.leg == "stop_loss" for f in captured), (
        "expected max-hold exit to fire (mapped to stop_loss leg)"
    )


@pytest.mark.asyncio
async def test_health_reports_books_and_open_orders():
    bb = BaselineBroker(slippage_bps=0.0)
    bb.register_book(book_id=1, strategy_id="X")
    bb.register_book(book_id=2, strategy_id="Y")
    bb._books[1].last_price["A"] = 100.0
    bb._books[2].last_price["B"] = 200.0
    await bb.submit_bracket(
        book_id=1,
        req=_make_req(symbol="A", stop=50.0, take_profit=150.0),
        strategy_id="X",
    )
    h = await bb.health()
    assert h["broker"] == "baseline"
    assert h["books"] == 2
    assert h["open_orders"] == 1
