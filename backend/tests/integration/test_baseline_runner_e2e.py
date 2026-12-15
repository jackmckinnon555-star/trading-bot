"""BaselineRunner end-to-end (P.41.H Phase B).

Boot the runner with a stub always-emit strategy + a real DB + the
in-memory BaselineBroker, advance one tick, force an exit, and verify:
  - book opened automatically
  - OPEN trade row written on entry fill
  - CLOSED trade row + book equity updated on exit fill
  - Drawdown breaker pauses the book after a configured loss
"""
from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from app.db.repos.baseline_book_repo import BaselineBookRepo
from app.db.repos.baseline_trade_repo import BaselineTradeRepo
from app.modules.baseline.book_manager import BookManager
from app.modules.baseline.runner import BaselineRunner
from app.modules.market_data.baseline_broker import BaselineBroker
from app.modules.strategies.base import (
    BracketSpec,
    PlatformCtx,
    SizeHint,
    TradeProposal,
)


class _OneShotStrategy:
    """Emits exactly one proposal across all ticks. Used to verify the
    runner submits + tracks + closes a position end-to-end."""

    id = "TEST_ONE_SHOT"

    def __init__(self) -> None:
        self._emitted = False

    async def warmup(self, ctx: PlatformCtx) -> None:
        return None

    async def emit_proposals(
        self, ctx: PlatformCtx,
    ) -> AsyncIterator[TradeProposal]:
        if self._emitted:
            return
        self._emitted = True
        yield TradeProposal(
            strategy_id=self.id,
            tenant_id=ctx.tenant_id,
            symbol="AAPL",
            side="BUY",
            size_hint=SizeHint(fixed_qty=10),
            bracket=BracketSpec(
                entry_price=150.0,
                stop_price=148.0,
                target_price=153.0,
                max_hold_seconds=3600,
            ),
            rationale="test",
            confidence=0.8,
        )


@pytest.mark.asyncio
async def test_baseline_runner_full_cycle(db):
    book_repo = BaselineBookRepo(db)
    trade_repo = BaselineTradeRepo(db)
    broker = BaselineBroker(slippage_bps=0.0)
    book_manager = BookManager(
        book_repo=book_repo,
        trade_repo=trade_repo,
        broker=broker,
        starting_equity_per_strategy=10_000.0,
    )
    strategy = _OneShotStrategy()
    runner = BaselineRunner(
        broker=broker,
        book_manager=book_manager,
        book_repo=book_repo,
        trade_repo=trade_repo,
        strategies=[strategy],
    )

    await runner.warmup()
    book_id = book_manager.book_id_for(strategy.id)
    assert book_id is not None

    # First tick: strategy emits → broker accepts → entry fill fires.
    await runner.tick()
    open_rows = await trade_repo.list_for_book(book_id)
    assert len(open_rows) == 1
    assert open_rows[0].status == "OPEN"
    assert open_rows[0].symbol == "AAPL"

    # Force the broker to a take-profit by setting price above target.
    broker._books[book_id].last_price["AAPL"] = 160.0
    await runner.tick()

    closed = await trade_repo.get(open_rows[0].id)
    assert closed is not None
    assert closed.status == "CLOSED"
    assert closed.reason == "TARGET"
    assert closed.pnl is not None
    assert closed.pnl > 0

    # Book equity updated after the close.
    book = await book_repo.get(book_id)
    assert book is not None
    assert book.current_equity > 10_000.0


@pytest.mark.asyncio
async def test_baseline_runner_emits_audit_on_exit(db):
    """P.45.Y — every baseline exit fill must emit a
    `BASELINE_STRATEGY_TRADE_CLOSED` audit row so LIVE DECISIONS shows
    closes alongside the existing `BASELINE_STRATEGY_TRADE_SUBMITTED`
    entries. Without this the operator sees only BUYs even though
    trades close in the DB on a ~20-second cadence."""
    book_repo = BaselineBookRepo(db)
    trade_repo = BaselineTradeRepo(db)
    broker = BaselineBroker(slippage_bps=0.0)
    book_manager = BookManager(
        book_repo=book_repo,
        trade_repo=trade_repo,
        broker=broker,
        starting_equity_per_strategy=10_000.0,
    )
    strategy = _OneShotStrategy()
    audit_calls: list[dict] = []

    class _StubAudit:
        async def record(self, *, action, user, payload):
            audit_calls.append(
                {"action": action, "user": user, "payload": payload}
            )

    runner = BaselineRunner(
        broker=broker,
        book_manager=book_manager,
        book_repo=book_repo,
        trade_repo=trade_repo,
        strategies=[strategy],
        audit_logger=_StubAudit(),
    )

    await runner.warmup()
    book_id = book_manager.book_id_for(strategy.id)

    # Entry tick.
    await runner.tick()
    # Force a take-profit close on the next tick.
    broker._books[book_id].last_price["AAPL"] = 160.0
    await runner.tick()

    actions = [c["action"] for c in audit_calls]
    assert "BASELINE_STRATEGY_TRADE_SUBMITTED" in actions
    assert "BASELINE_STRATEGY_TRADE_CLOSED" in actions

    close = next(
        c for c in audit_calls if c["action"] == "BASELINE_STRATEGY_TRADE_CLOSED"
    )
    p = close["payload"]
    assert p["source"] == "BASELINE"
    assert p["symbol"] == "AAPL"
    assert p["side"] == "BUY"  # original entry side preserved
    assert p["reason"] == "TARGET"
    assert p["pnl"] > 0
    assert "trade_id" in p
    assert "exit_price" in p
    assert "entry_price" in p


@pytest.mark.asyncio
async def test_baseline_runner_drawdown_pauses_book(db):
    book_repo = BaselineBookRepo(db)
    trade_repo = BaselineTradeRepo(db)
    broker = BaselineBroker(slippage_bps=0.0)
    book_manager = BookManager(
        book_repo=book_repo,
        trade_repo=trade_repo,
        broker=broker,
        starting_equity_per_strategy=10_000.0,
    )
    strategy = _OneShotStrategy()
    runner = BaselineRunner(
        broker=broker,
        book_manager=book_manager,
        book_repo=book_repo,
        trade_repo=trade_repo,
        strategies=[strategy],
        drawdown_pause_pct=0.001,  # trip on any loss
    )
    await runner.warmup()
    book_id = book_manager.book_id_for(strategy.id)

    # Tick once → entry fill.
    await runner.tick()
    open_rows = await trade_repo.list_for_book(book_id)
    assert len(open_rows) == 1

    # Drive price below stop → exit fires on next tick.
    broker._books[book_id].last_price["AAPL"] = 140.0
    await runner.tick()

    closed = await trade_repo.get(open_rows[0].id)
    assert closed is not None
    assert closed.status == "CLOSED"
    assert closed.reason == "STOP"

    # Book should now be paused — drawdown > 0.1%.
    assert book_id in runner._paused_books

    # clear_pauses lifts the gate.
    runner.clear_pauses()
    assert book_id not in runner._paused_books
