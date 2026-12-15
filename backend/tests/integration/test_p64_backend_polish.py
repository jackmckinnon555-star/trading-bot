"""P.64.C — backend robustness/perf polish.

Covers: the bounded CSV export (no more unbounded SELECT *) and the SQL-side
time filter on the unified trades query (was filtered in Python after a
count-limited fetch).
"""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.api.reports import export_csv
from app.db.repos.trades_repo import TradesRepo


async def _insert(repo, *, symbol, entry_dt, status="CLOSED"):
    return await repo.insert({
        "symbol": symbol,
        "side": "BUY",
        "entry_time": entry_dt,
        "entry_price": 100.0,
        "qty": 1,
        "status": status,
    })


async def _read_csv(resp) -> list[str]:
    chunks = []
    async for c in resp.body_iterator:
        chunks.append(c if isinstance(c, bytes) else c.encode())
    text = b"".join(chunks).decode()
    return [ln for ln in text.splitlines() if ln.strip()]


@pytest.mark.asyncio
async def test_export_csv_respects_limit(db):
    repo = TradesRepo(db)
    now = datetime.now()
    for i in range(5):
        await _insert(repo, symbol=f"S{i}", entry_dt=now - timedelta(hours=i))

    resp = await export_csv(table="trades", limit=2, db=db)
    lines = await _read_csv(resp)
    # header + 2 data rows
    assert len(lines) == 3, lines


@pytest.mark.asyncio
async def test_export_csv_clamps_to_max(db):
    # A huge requested limit is clamped to MAX_EXPORT_LIMIT (no crash).
    repo = TradesRepo(db)
    await _insert(repo, symbol="AAPL", entry_dt=datetime.now())
    resp = await export_csv(table="trades", limit=10_000_000, db=db)
    lines = await _read_csv(resp)
    assert len(lines) == 2  # header + 1 row


@pytest.mark.asyncio
async def test_unified_time_filter_is_sql_side(db):
    repo = TradesRepo(db)
    today = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
    old = today - timedelta(days=30)
    await _insert(repo, symbol="NEW", entry_dt=today)
    await _insert(repo, symbol="OLD", entry_dt=old)

    rows = await repo.list_recent_unified(
        include_baseline=True, since=today - timedelta(days=1)
    )
    syms = {r.symbol for r in rows}
    assert "NEW" in syms
    assert "OLD" not in syms  # excluded by the SQL `since` bound

    # until bound
    rows2 = await repo.list_recent_unified(
        include_baseline=True, until=today - timedelta(days=1)
    )
    syms2 = {r.symbol for r in rows2}
    assert "OLD" in syms2 and "NEW" not in syms2
