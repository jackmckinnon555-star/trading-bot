"""P.41.J — TradesRepo.list_recent_unified() merges primary + baseline trades.

The dashboard's OpenPositions / TodayTrades panels need to surface
baseline activity. Baseline rows live in `baseline_trades`; primary
rows live in `trades`. The unified query merges both, tags baseline
rows with source="BASELINE", and sorts by entry_time DESC.
"""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.db.models import BaselineBookModel, BaselineTradeModel, TradeModel
from app.db.repos.trades_repo import TradesRepo


async def _insert_primary(db, **fields) -> int:
    async with db.session() as s:
        row = TradeModel(**fields)
        s.add(row)
        await s.commit()
        await s.refresh(row)
        return int(row.id)


async def _insert_baseline_book(db, *, strategy_id: str) -> int:
    async with db.session() as s:
        row = BaselineBookModel(
            tenant_id="default",
            strategy_id=strategy_id,
            starting_equity=10_000.0,
            current_equity=10_000.0,
        )
        s.add(row)
        await s.commit()
        await s.refresh(row)
        return int(row.id)


async def _insert_baseline_trade(db, *, book_id: int, **fields) -> int:
    async with db.session() as s:
        row = BaselineTradeModel(
            tenant_id="default",
            book_id=book_id,
            **fields,
        )
        s.add(row)
        await s.commit()
        await s.refresh(row)
        return int(row.id)


@pytest.mark.asyncio
async def test_unified_empty_db_returns_empty_list(db):
    repo = TradesRepo(db)
    rows = await repo.list_recent_unified()
    assert rows == []


@pytest.mark.asyncio
async def test_unified_primary_only(db):
    now = datetime.utcnow()
    await _insert_primary(
        db,
        symbol="AAPL",
        side="BUY",
        entry_time=now - timedelta(hours=1),
        entry_price=195.0,
        qty=10,
        status="OPEN",
        source="PAPER",
    )
    repo = TradesRepo(db)
    rows = await repo.list_recent_unified()
    assert len(rows) == 1
    assert rows[0].source == "PAPER"
    assert rows[0].symbol == "AAPL"
    assert rows[0].strategy_id is None


@pytest.mark.asyncio
async def test_unified_baseline_only_tagged_BASELINE(db):
    now = datetime.utcnow()
    book_id = await _insert_baseline_book(db, strategy_id="MOMENTUM_V2")
    await _insert_baseline_trade(
        db,
        book_id=book_id,
        strategy_id="MOMENTUM_V2",
        symbol="MSFT",
        side="BUY",
        entry_time=now - timedelta(minutes=30),
        entry_price=400.0,
        qty=5,
        status="OPEN",
    )
    repo = TradesRepo(db)
    rows = await repo.list_recent_unified()
    assert len(rows) == 1
    assert rows[0].source == "BASELINE"
    assert rows[0].symbol == "MSFT"
    assert rows[0].strategy_id == "MOMENTUM_V2"


@pytest.mark.asyncio
async def test_unified_mixed_sorted_by_entry_time_desc(db):
    now = datetime.utcnow()
    # Older primary trade
    await _insert_primary(
        db,
        symbol="GOOG",
        side="BUY",
        entry_time=now - timedelta(hours=2),
        entry_price=180.0,
        qty=3,
        status="CLOSED",
        source="PAPER",
        pnl=12.0,
    )
    # Newer baseline trade
    book_id = await _insert_baseline_book(db, strategy_id="CALENDAR_SEASONALITY")
    await _insert_baseline_trade(
        db,
        book_id=book_id,
        strategy_id="CALENDAR_SEASONALITY",
        symbol="SPY",
        side="BUY",
        entry_time=now - timedelta(minutes=10),
        entry_price=500.0,
        qty=2,
        status="OPEN",
    )
    # Newest primary trade
    await _insert_primary(
        db,
        symbol="NVDA",
        side="BUY",
        entry_time=now - timedelta(minutes=2),
        entry_price=900.0,
        qty=1,
        status="OPEN",
        source=None,  # default → "PRIMARY"
    )

    repo = TradesRepo(db)
    rows = await repo.list_recent_unified()
    assert len(rows) == 3
    # Sorted newest first
    assert rows[0].symbol == "NVDA"
    assert rows[0].source == "PRIMARY"
    assert rows[1].symbol == "SPY"
    assert rows[1].source == "BASELINE"
    assert rows[2].symbol == "GOOG"
    assert rows[2].source == "PAPER"


@pytest.mark.asyncio
async def test_unified_excludes_baseline_when_flag_false(db):
    now = datetime.utcnow()
    book_id = await _insert_baseline_book(db, strategy_id="MOMENTUM_V2")
    await _insert_baseline_trade(
        db,
        book_id=book_id,
        strategy_id="MOMENTUM_V2",
        symbol="MSFT",
        side="BUY",
        entry_time=now,
        entry_price=400.0,
        qty=5,
        status="OPEN",
    )
    repo = TradesRepo(db)
    rows = await repo.list_recent_unified(include_baseline=False)
    assert rows == []
