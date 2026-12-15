"""P.28.A2 — EquityCurveRepo.write tests.

Without this writer, DrawdownThrottle reads an empty
`equity_curve_snapshots` table and silently no-ops.
"""
from __future__ import annotations
from datetime import datetime, timezone, timedelta

import pytest

from app.db.repos.equity_curve_repo import EquityCurveRepo


@pytest.mark.asyncio
async def test_write_persists_row(db) -> None:
    repo = EquityCurveRepo(db)
    new_id = await repo.write(
        realized_pnl=100.0,
        unrealized_pnl=25.0,
        open_positions=2,
    )
    assert isinstance(new_id, int)
    assert new_id > 0

    rows = await repo.list_recent(limit=10)
    assert len(rows) == 1
    assert rows[0].realized_pnl == pytest.approx(100.0)
    assert rows[0].unrealized_pnl == pytest.approx(25.0)
    assert rows[0].combined_pnl == pytest.approx(125.0)
    assert rows[0].open_positions == 2


@pytest.mark.asyncio
async def test_write_combined_defaults_to_sum(db) -> None:
    repo = EquityCurveRepo(db)
    await repo.write(realized_pnl=80.0, unrealized_pnl=-30.0)
    rows = await repo.list_recent()
    assert rows[0].combined_pnl == pytest.approx(50.0)


@pytest.mark.asyncio
async def test_write_explicit_combined_overrides_sum(db) -> None:
    repo = EquityCurveRepo(db)
    await repo.write(
        realized_pnl=80.0,
        unrealized_pnl=-30.0,
        combined_pnl=999.0,
    )
    rows = await repo.list_recent()
    assert rows[0].combined_pnl == pytest.approx(999.0)


@pytest.mark.asyncio
async def test_write_supports_explicit_ts(db) -> None:
    repo = EquityCurveRepo(db)
    ts = datetime.now(timezone.utc) - timedelta(hours=1)
    await repo.write(ts=ts, realized_pnl=10.0, unrealized_pnl=0.0)
    rows = await repo.list_recent()
    # Naive comparison since model column stores naive UTC
    assert rows[0].ts == ts.replace(tzinfo=None)


@pytest.mark.asyncio
async def test_write_persists_account_equity(db) -> None:
    # P.56 — absolute broker account equity round-trips; NULL when omitted.
    repo = EquityCurveRepo(db)
    await repo.write(
        realized_pnl=0.0, unrealized_pnl=0.0, account_equity=103_792.06
    )
    await repo.write(realized_pnl=0.0, unrealized_pnl=0.0)  # no account_equity
    rows = await repo.list_recent()
    assert rows[0].account_equity == pytest.approx(103_792.06)
    assert rows[1].account_equity is None


@pytest.mark.asyncio
async def test_latest_account_equity_returns_most_recent_non_null(db) -> None:
    # P.74 — the P/L header's last-known fallback. Returns the most-recent row
    # that CARRIES an account_equity, skipping newer NULL-account rows (e.g. a
    # DEMO snapshot or a write during a broker outage).
    repo = EquityCurveRepo(db)
    base = datetime.now(timezone.utc) - timedelta(hours=3)
    await repo.write(
        ts=base, realized_pnl=0.0, unrealized_pnl=0.0, account_equity=100_000.0
    )
    await repo.write(
        ts=base + timedelta(hours=1), realized_pnl=0.0, unrealized_pnl=0.0,
        account_equity=101_500.0,
    )
    # Newest row has NO account_equity (broker was unreachable at write time).
    await repo.write(
        ts=base + timedelta(hours=2), realized_pnl=0.0, unrealized_pnl=0.0,
    )
    got = await repo.latest_account_equity()
    assert got is not None
    equity, ts = got
    assert equity == pytest.approx(101_500.0)  # the newest NON-NULL value
    assert ts is not None and ts.tzinfo is not None  # tz-aware for isoformat()


@pytest.mark.asyncio
async def test_latest_account_equity_none_when_empty_or_all_null(db) -> None:
    repo = EquityCurveRepo(db)
    assert await repo.latest_account_equity() is None
    await repo.write(realized_pnl=0.0, unrealized_pnl=0.0)  # no account_equity
    assert await repo.latest_account_equity() is None


@pytest.mark.asyncio
async def test_drawdown_throttle_observes_writer_output(db) -> None:
    """Integration-style: writer populates table → throttle reader sees."""
    repo = EquityCurveRepo(db)
    # Write a sequence simulating a 6% drawdown
    await repo.write(realized_pnl=0.0, unrealized_pnl=100.0)
    await repo.write(realized_pnl=0.0, unrealized_pnl=80.0)
    await repo.write(realized_pnl=0.0, unrealized_pnl=70.0)
    await repo.write(realized_pnl=0.0, unrealized_pnl=94.0)  # 6% off peak
    rows = await repo.list_recent()
    assert len(rows) == 4
    # Chronological (oldest → newest)
    assert rows[0].combined_pnl == pytest.approx(100.0)
    assert rows[-1].combined_pnl == pytest.approx(94.0)
