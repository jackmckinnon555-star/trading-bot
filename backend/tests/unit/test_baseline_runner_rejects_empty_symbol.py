"""P.41.J — BaselineRunner._submit rejects proposals with empty/missing symbol.

A bug-ridden strategy could emit TradeProposal(symbol="") or symbol=None.
Previously this produced STRATEGY_TRADE_SUBMITTED audit rows with no
symbol, which the DecisionFeed rendered as "Bought ?". The runner now
logs a WARN + skips the proposal without any DB write or audit row.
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


class _BadSymbolStrategy:
    """Emits one proposal with a configurable bogus symbol value."""

    id = "TEST_BAD_SYMBOL"

    def __init__(self, *, symbol_value) -> None:
        self._symbol_value = symbol_value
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
            symbol=self._symbol_value,  # type: ignore[arg-type]
            side="BUY",
            size_hint=SizeHint(fixed_qty=10),
            bracket=BracketSpec(
                entry_price=150.0,
                stop_price=148.0,
                target_price=153.0,
                max_hold_seconds=3600,
            ),
            rationale="test bad symbol",
            confidence=0.8,
        )


async def _run_one_tick_with(symbol_value, db) -> int:
    """Returns the number of baseline_trades rows written after one tick.
    A non-zero count means the runner accepted the bogus proposal."""
    book_repo = BaselineBookRepo(db)
    trade_repo = BaselineTradeRepo(db)
    broker = BaselineBroker(slippage_bps=0.0)
    book_manager = BookManager(
        book_repo=book_repo,
        trade_repo=trade_repo,
        broker=broker,
        starting_equity_per_strategy=10_000.0,
    )
    strategy = _BadSymbolStrategy(symbol_value=symbol_value)
    runner = BaselineRunner(
        broker=broker,
        book_manager=book_manager,
        book_repo=book_repo,
        trade_repo=trade_repo,
        strategies=[strategy],
        audit_logger=None,
        tenant_id="default",
    )
    await runner.warmup()
    await runner.tick()
    rows = await trade_repo.list_recent(limit=10)
    return len(rows)


@pytest.mark.asyncio
async def test_submit_skips_empty_string_symbol(db):
    """`TradeProposal(symbol="")` must not produce a baseline trade."""
    n = await _run_one_tick_with("", db)
    assert n == 0


@pytest.mark.asyncio
async def test_submit_skips_none_symbol(db):
    """`TradeProposal(symbol=None)` must not produce a baseline trade."""
    n = await _run_one_tick_with(None, db)  # type: ignore[arg-type]
    assert n == 0


@pytest.mark.asyncio
async def test_submit_skips_whitespace_only_symbol(db):
    """`TradeProposal(symbol="   ")` must not produce a baseline trade."""
    n = await _run_one_tick_with("   ", db)
    assert n == 0
