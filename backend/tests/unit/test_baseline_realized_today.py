"""P.71 — BaselineTradeRepo.realized_pnl_today() + realized_pnl_total().

The dashboard header was structurally blind to the BASELINE (validation) book:
`realized_pnl_today()` only summed the primary `trades` table, so an operator
whose visible activity is entirely in the shadow book saw "Bot P/L: 0". These
aggregates surface the validation book's realized P&L (mirroring
TradesRepo.realized_pnl_today's ET-midnight boundary + NULL-skip)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.db.repos.baseline_book_repo import BaselineBookRepo
from app.db.repos.baseline_trade_repo import BaselineTradeRepo


def _naive_utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def _book(db) -> int:
    # baseline_trades.book_id has a FK to baseline_books — open a real book.
    return await BaselineBookRepo(db).open_book(
        strategy_id="PAIRS_STAT_ARB", starting_equity=10_000.0
    )


async def _insert_closed(
    repo: BaselineTradeRepo, book_id: int, *, pnl: float, exit_dt: datetime,
) -> int:
    tid = await repo.insert({
        "tenant_id": "default", "book_id": book_id, "strategy_id": "PAIRS_STAT_ARB",
        "symbol": "AAPL", "side": "BUY",
        "entry_time": exit_dt - timedelta(hours=1),
        "entry_price": 100.0, "qty": 1, "status": "OPEN",
    })
    await repo.mark_closed(
        tid, exit_time=exit_dt, exit_price=100.0 + pnl, pnl=pnl,
        pnl_pct=pnl / 100.0, reason="TARGET" if pnl > 0 else "STOP",
    )
    return tid


@pytest.mark.asyncio
async def test_today_sum(db):
    repo = BaselineTradeRepo(db)
    book = await _book(db)
    now = _naive_utc_now()
    await _insert_closed(repo, book, pnl=101.0, exit_dt=now)
    await _insert_closed(repo, book, pnl=-44.0, exit_dt=now)
    assert await repo.realized_pnl_today() == pytest.approx(57.0)


@pytest.mark.asyncio
async def test_yesterday_excluded_from_today(db):
    repo = BaselineTradeRepo(db)
    book = await _book(db)
    await _insert_closed(repo, book, pnl=999.0, exit_dt=_naive_utc_now() - timedelta(days=2))
    await _insert_closed(repo, book, pnl=12.0, exit_dt=_naive_utc_now())
    assert await repo.realized_pnl_today() == pytest.approx(12.0)


@pytest.mark.asyncio
async def test_null_pnl_and_open_excluded(db):
    repo = BaselineTradeRepo(db)
    book = await _book(db)
    # An OPEN row (never closed) must not count even with pnl set.
    await repo.insert({
        "tenant_id": "default", "book_id": book, "strategy_id": "ORB_BREAKOUT",
        "symbol": "MSFT", "side": "BUY", "entry_time": _naive_utc_now(),
        "entry_price": 400.0, "qty": 1, "status": "OPEN", "pnl": 123.0,
    })
    await _insert_closed(repo, book, pnl=5.0, exit_dt=_naive_utc_now())
    assert await repo.realized_pnl_today() == pytest.approx(5.0)


@pytest.mark.asyncio
async def test_total_sums_all_closed(db):
    repo = BaselineTradeRepo(db)
    book = await _book(db)
    await _insert_closed(repo, book, pnl=100.0, exit_dt=_naive_utc_now() - timedelta(days=3))
    await _insert_closed(repo, book, pnl=50.0, exit_dt=_naive_utc_now())
    assert await repo.realized_pnl_total() == pytest.approx(150.0)


@pytest.mark.asyncio
async def test_empty_returns_zero(db):
    repo = BaselineTradeRepo(db)
    assert await repo.realized_pnl_today() == 0.0
    assert await repo.realized_pnl_total() == 0.0


@pytest.mark.asyncio
async def test_et_day_boundary(db):
    repo = BaselineTradeRepo(db)
    book = await _book(db)
    et = ZoneInfo("America/New_York")
    day_start = (
        datetime.now(et).replace(hour=0, minute=0, second=0, microsecond=0)
        .astimezone(UTC).replace(tzinfo=None)
    )
    await _insert_closed(repo, book, pnl=100.0, exit_dt=day_start - timedelta(minutes=5))
    await _insert_closed(repo, book, pnl=7.0, exit_dt=day_start + timedelta(minutes=5))
    assert await repo.realized_pnl_today() == pytest.approx(7.0)
