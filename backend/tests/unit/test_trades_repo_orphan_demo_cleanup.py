"""P.46.D — Unit tests for the DEMO orphan-trades cleanup.

Mirrors the BaselineRunner orphan sweep (P.45.Z): on DEMO boot, the
primary `trades` table can accumulate OPEN virtual rows whose fills
never closed. This repo method marks them CANCELED with reason
`ORPHANED_AT_RESTART_DEMO` so the orchestrator's `list_open()` view
isn't polluted with ghost positions.

Critical contract: must NEVER touch real-broker trades (non-`demo-*`
order IDs). Reconciler owns those.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio

from app.db.models import Base, TradeModel
from app.db.repos.trades_repo import TradesRepo
from app.db.session import Database


@pytest_asyncio.fixture
async def repo(tmp_path):
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'trades.db'}"
    db = await Database.connect(db_url)
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield TradesRepo(db), db
    await db.close()


def _make_trade(
    symbol="AAPL",
    side="BUY",
    *,
    minutes_ago: int = 0,
    status: str = "OPEN",
    alpaca_order_id: str = "demo-aaa",
    source: str | None = "DEMO",
) -> TradeModel:
    entry = datetime.now(UTC) - timedelta(minutes=minutes_ago)
    return TradeModel(
        symbol=symbol,
        side=side,
        entry_time=entry.replace(tzinfo=None),
        entry_price=100.0,
        qty=10,
        status=status,
        alpaca_order_id=alpaca_order_id,
        source=source,
    )


@pytest.mark.asyncio
async def test_cleanup_marks_old_demo_open_trades_canceled(repo):
    r, db = repo
    # 2 demo OPEN trades > 1h old; 1 demo OPEN < 1h old.
    async with db.session() as s:
        s.add_all([
            _make_trade(minutes_ago=120, alpaca_order_id="demo-old1"),
            _make_trade(minutes_ago=180, alpaca_order_id="demo-old2"),
            _make_trade(minutes_ago=5, alpaca_order_id="demo-fresh"),
        ])
        await s.commit()

    n = await r.mark_orphaned_demo_open_as_canceled(older_than_seconds=3600)
    assert n == 2

    open_rows = await r.list_open()
    assert len(open_rows) == 1
    assert open_rows[0].alpaca_order_id == "demo-fresh"


@pytest.mark.asyncio
async def test_cleanup_never_touches_real_broker_trades(repo):
    """REGRESSION GUARD — Reconciler owns non-demo trades."""
    r, db = repo
    async with db.session() as s:
        s.add_all([
            _make_trade(
                minutes_ago=600,
                alpaca_order_id="real-paper-abc123",
                source="PAPER",
            ),
            _make_trade(
                minutes_ago=600,
                alpaca_order_id="alpaca-live-xyz",
                source="LIVE",
            ),
            _make_trade(
                minutes_ago=600,
                alpaca_order_id="demo-stuck",
                source="DEMO",
            ),
        ])
        await s.commit()

    n = await r.mark_orphaned_demo_open_as_canceled(older_than_seconds=3600)
    assert n == 1  # only the demo-* one
    open_rows = await r.list_open()
    # The 2 real-broker rows remain OPEN.
    open_ids = sorted([t.alpaca_order_id for t in open_rows])
    assert open_ids == ["alpaca-live-xyz", "real-paper-abc123"]


@pytest.mark.asyncio
async def test_cleanup_is_idempotent(repo):
    r, db = repo
    async with db.session() as s:
        s.add(_make_trade(minutes_ago=120, alpaca_order_id="demo-stuck"))
        await s.commit()

    n1 = await r.mark_orphaned_demo_open_as_canceled(older_than_seconds=3600)
    assert n1 == 1
    # Second call should be a no-op (row is now CANCELED).
    n2 = await r.mark_orphaned_demo_open_as_canceled(older_than_seconds=3600)
    assert n2 == 0


@pytest.mark.asyncio
async def test_cleanup_returns_zero_on_empty_table(repo):
    r, _ = repo
    n = await r.mark_orphaned_demo_open_as_canceled(older_than_seconds=3600)
    assert n == 0
