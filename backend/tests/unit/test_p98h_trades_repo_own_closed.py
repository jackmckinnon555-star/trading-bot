"""P.98 H — the repo reads for THIS system's own closed book.

Own book = rows whose `source` is the current mode. RECONCILED rows (other
installs' fills on a shared key), other modes' rows, OPEN and CANCELED rows
never match; a close with no P&L is returned (so it can be counted) but is
never summed; an estimated mark is summed and disclosed.
"""
from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.db.models import TradeModel
from app.db.repos.trades_repo import TradesRepo

SINCE = datetime(2026, 9, 9, 0, 0)


async def _add(db, **kw):
    row = dict(
        symbol="AAPL",
        side="BUY",
        entry_time=datetime(2026, 9, 9, 14, 0),
        entry_price=100.0,
        qty=10,
        status="CLOSED",
        source="PAPER",
        exit_time=datetime(2026, 9, 9, 18, 0),
        exit_price=101.0,
        pnl=10.0,
        reason="TARGET",
    )
    row.update(kw)
    async with db.session() as s:
        s.add(TradeModel(**row))
        await s.commit()


async def _seed(db):
    # This system's book (PAPER), in exit order.
    await _add(db, exit_time=datetime(2026, 9, 9, 15, 0), pnl=10.0)
    await _add(db, exit_time=datetime(2026, 9, 9, 16, 0), pnl=None)
    await _add(
        db, exit_time=datetime(2026, 9, 9, 17, 0), pnl=-4.0, reason="CLOSE_EST",
        entry_time=datetime(2026, 9, 8, 14, 0),
    )
    # Before the window.
    await _add(db, exit_time=datetime(2026, 9, 8, 18, 0), pnl=500.0)
    # Decoys that are not this system's closed book.
    await _add(db, status="OPEN", exit_time=None, pnl=None)
    await _add(db, status="CANCELED", pnl=None, reason="NEVER_FILLED")
    await _add(db, source="LIVE", pnl=999.0)
    await _add(db, source="DEMO", pnl=888.0)
    await _add(db, source="RECONCILED", pnl=777.0, reason="RECONCILED_EXTERNAL")


@pytest.mark.asyncio
async def test_rows_are_scoped_to_this_systems_closed_book(db):
    await _seed(db)
    rows = await TradesRepo(db).own_closed_rows_since(source="PAPER", since=SINCE)
    assert [r.pnl for r in rows] == [10.0, None, -4.0]
    assert [r.exit_time for r in rows] == [
        datetime(2026, 9, 9, 15, 0),
        datetime(2026, 9, 9, 16, 0),
        datetime(2026, 9, 9, 17, 0),
    ]
    assert rows[2].reason == "CLOSE_EST"


@pytest.mark.asyncio
async def test_summary_counts_unpriced_and_estimated_without_guessing(db):
    await _seed(db)
    summary = await TradesRepo(db).own_closed_summary_since(
        source="PAPER", since=datetime(2026, 9, 9, 0, 0, tzinfo=UTC)
    )
    assert summary == {
        "realized": 6.0,
        "estimated": -4.0,
        "n_closed": 3,
        "n_priced": 2,
        "n_unpriced": 1,
        "n_estimated": 1,
        "n_entered_before": 1,
    }


@pytest.mark.asyncio
async def test_an_aware_since_matches_the_naive_column(db):
    await _seed(db)
    repo = TradesRepo(db)
    naive = await repo.own_closed_rows_since(source="PAPER", since=SINCE)
    aware = await repo.own_closed_rows_since(
        source="PAPER", since=SINCE.replace(tzinfo=UTC)
    )
    assert naive == aware


@pytest.mark.asyncio
async def test_no_since_reads_the_whole_own_book(db):
    await _seed(db)
    rows = await TradesRepo(db).own_closed_rows_since(source="paper")
    assert [r.pnl for r in rows] == [500.0, 10.0, None, -4.0]


@pytest.mark.asyncio
async def test_other_modes_see_only_their_own_rows(db):
    await _seed(db)
    repo = TradesRepo(db)
    assert [r.pnl for r in await repo.own_closed_rows_since(source="LIVE")] == [999.0]
    assert [r.pnl for r in await repo.own_closed_rows_since(source="DEMO")] == [888.0]


@pytest.mark.parametrize("bad", ["", "   ", None])
def test_an_empty_source_is_refused_not_widened(bad):
    with pytest.raises(ValueError):
        TradesRepo._own_closed_conds(bad, None)
