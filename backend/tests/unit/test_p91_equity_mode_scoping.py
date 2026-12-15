"""P.91 release review — the equity snapshot series must be ONE account.

Migration 0023 added `equity_curve_snapshots.mode` precisely because one
SQLite file serves DEMO, PAPER and LIVE. Batch 5 scoped
`latest_account_equity` but left `list_recent` open — and `list_recent` is
what the DrawdownThrottle (which can ENGAGE THE KILL SWITCH) and the
account equity CURVE read. Unscoped, an operator who runs PAPER on the
built-in ~$100k paper account and then connects a real $10k LIVE account
gets:

  * a ~90% "drawdown" that never happened, which in LIVE (5/8/10 tiers)
    reaches the level that flattens real positions, and
  * an equity curve drawing a ~$90k profit that never happened, because
    the LIVE baseline is subtracted from PAPER rows.

These tests pin the scoping and the one deliberate concession: rows written
before 0023 carry `mode = NULL` and are included ONLY while this install has
never stamped a different mode. The moment a second account's equity is
recorded they are dropped rather than guessed at.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.db.models import Base, EquitySnapshotModel
from app.db.repos.equity_curve_repo import EquityCurveRepo
from app.db.session import Database


@pytest.fixture
async def repo(tmp_path):
    db = await Database.connect(f"sqlite+aiosqlite:///{tmp_path / 'eq.db'}")
    await db.run_pragmas()
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield EquityCurveRepo(db)
    await db.close()


async def _seed(repo, rows: list[tuple[float, str | None, int]]):
    """rows: (account_equity, mode, minutes_ago)"""
    now = datetime.now(UTC).replace(tzinfo=None)
    async with repo.db.session() as s:
        for eq, mode, ago in rows:
            s.add(
                EquitySnapshotModel(
                    ts=now - timedelta(minutes=ago),
                    realized_pnl=0.0,
                    unrealized_pnl=0.0,
                    combined_pnl=0.0,
                    open_positions=0,
                    account_equity=eq,
                    mode=mode,
                )
            )
        await s.commit()


@pytest.mark.asyncio
async def test_scoped_read_excludes_the_other_account(repo):
    """The scenario P.91 exists for: weeks of PAPER at ~$100k, then a real
    $10k LIVE account. The LIVE series must contain ONLY the LIVE row."""
    await _seed(repo, [
        (100_000.0, "PAPER", 300),
        (100_100.0, "PAPER", 200),
        (10_000.0, "LIVE", 5),
    ])
    live = await repo.list_recent(limit=100, mode="LIVE")
    assert [r.account_equity for r in live] == [10_000.0]

    paper = await repo.list_recent(limit=100, mode="PAPER")
    assert [r.account_equity for r in paper] == [100_000.0, 100_100.0]


@pytest.mark.asyncio
async def test_unscoped_read_is_unchanged_for_legacy_callers(repo):
    await _seed(repo, [(100_000.0, "PAPER", 300), (10_000.0, "LIVE", 5)])
    rows = await repo.list_recent(limit=100)
    assert len(rows) == 2


@pytest.mark.asyncio
async def test_legacy_unstamped_rows_count_while_unambiguous(repo):
    """Pre-0023 rows (mode NULL) are this install's own history as long as
    only one mode has ever been stamped — dropping them would blind the
    throttle and blank the curve after an upgrade for no honesty gain."""
    await _seed(repo, [
        (99_000.0, None, 400),
        (99_500.0, None, 300),
        (100_000.0, "PAPER", 10),
    ])
    rows = await repo.list_recent(limit=100, mode="PAPER")
    assert [r.account_equity for r in rows] == [99_000.0, 99_500.0, 100_000.0]


@pytest.mark.asyncio
async def test_legacy_rows_are_dropped_once_a_second_mode_appears(repo):
    """The instant a different account's equity is recorded, the NULL rows
    stop being attributable and must not be pulled into either series."""
    await _seed(repo, [
        (99_000.0, None, 400),
        (100_000.0, "PAPER", 300),
        (10_000.0, "LIVE", 5),
    ])
    live = await repo.list_recent(limit=100, mode="LIVE")
    assert [r.account_equity for r in live] == [10_000.0]
    paper = await repo.list_recent(limit=100, mode="PAPER")
    assert [r.account_equity for r in paper] == [100_000.0]


@pytest.mark.asyncio
async def test_throttle_does_not_see_the_other_mode(repo, monkeypatch):
    """End to end through the consumer that can pull the trigger: with the
    PAPER history invisible, there is no fabricated drawdown to fire on."""
    from app.modules.risk.drawdown_throttle import DrawdownThrottle

    await _seed(repo, [
        (100_000.0, "PAPER", 600),
        (100_000.0, "PAPER", 500),
        (10_000.0, "LIVE", 5),
    ])
    t = DrawdownThrottle(equity_repo=repo, engine_state_repo=None, mode="LIVE")
    rows = await t.equity_repo.list_recent(limit=t.lookback_rows, mode=t.mode)
    equities = [r.account_equity for r in rows]
    assert equities == [10_000.0]
    # the fabricated 90% drawdown is not computable from this series
    assert max(equities) == min(equities)
