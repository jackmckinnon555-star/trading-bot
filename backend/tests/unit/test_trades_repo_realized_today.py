"""P.50.B1 — TradesRepo.realized_pnl_today().

Regression context: lifespan's equity-writer AND breaker loops called
`trades_repo.realized_pnl_today()` (and a `list_today()` fallback) since
their birth — but NEITHER method existed. The AttributeErrors were
silently swallowed, so realized P&L fed into the equity curve and the
DailyLossBreaker was always 0.0: the breaker was blind to realized
stop-out losses. These tests pin the real implementation.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.db.repos.trades_repo import TradesRepo


def _naive_utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def _insert_closed(
    repo: TradesRepo, *, pnl: float, exit_dt: datetime, source: str | None = None
) -> int:
    row = {
        "symbol": "AAPL",
        "side": "BUY",
        "entry_time": exit_dt - timedelta(hours=1),
        "entry_price": 100.0,
        "qty": 1,
        "status": "OPEN",
    }
    if source is not None:
        row["source"] = source
    tid = await repo.insert(row)
    await repo.mark_closed(
        tid,
        exit_time=exit_dt,
        exit_price=100.0 + pnl,
        pnl=pnl,
        pnl_pct=pnl / 100.0,
        reason="TARGET" if pnl > 0 else "STOP",
    )
    return tid


@pytest.mark.asyncio
async def test_method_exists_and_counts_today(db):
    """The wiring-level regression guard: the method EXISTS and sums
    today's closed pnl."""
    repo = TradesRepo(db)
    assert hasattr(repo, "realized_pnl_today")

    now = _naive_utc_now()
    await _insert_closed(repo, pnl=50.0, exit_dt=now)
    await _insert_closed(repo, pnl=-20.0, exit_dt=now)

    assert await repo.realized_pnl_today() == pytest.approx(30.0)


@pytest.mark.asyncio
async def test_yesterday_excluded(db):
    repo = TradesRepo(db)
    # Exit comfortably before today's ET midnight (2 days ago).
    old = _naive_utc_now() - timedelta(days=2)
    await _insert_closed(repo, pnl=999.0, exit_dt=old)
    await _insert_closed(repo, pnl=10.0, exit_dt=_naive_utc_now())
    assert await repo.realized_pnl_today() == pytest.approx(10.0)


@pytest.mark.asyncio
async def test_open_trades_excluded(db):
    repo = TradesRepo(db)
    # An OPEN trade (never closed) must not count even with pnl set.
    await repo.insert({
        "symbol": "MSFT",
        "side": "BUY",
        "entry_time": _naive_utc_now(),
        "entry_price": 400.0,
        "qty": 1,
        "status": "OPEN",
        "pnl": 123.0,
    })
    await _insert_closed(repo, pnl=5.0, exit_dt=_naive_utc_now())
    assert await repo.realized_pnl_today() == pytest.approx(5.0)


@pytest.mark.asyncio
async def test_empty_db_returns_zero(db):
    repo = TradesRepo(db)
    assert await repo.realized_pnl_today() == 0.0


@pytest.mark.asyncio
async def test_source_scopes_to_current_mode(db):
    """P.75 — the DailyLossBreaker must see only the CURRENT mode's realized
    P&L. A same-day DEMO→PAPER switch otherwise blends the morning's virtual
    DEMO P&L into the real-money loss ratio."""
    repo = TradesRepo(db)
    now = _naive_utc_now()
    # Morning: a big DEMO virtual gain. Afternoon: a real PAPER loss.
    await _insert_closed(repo, pnl=500.0, exit_dt=now, source="DEMO")
    await _insert_closed(repo, pnl=-40.0, exit_dt=now, source="PAPER")

    # Unscoped (back-compat) still sums everything.
    assert await repo.realized_pnl_today() == pytest.approx(460.0)
    # Scoped to PAPER sees ONLY the real -40 (the DEMO gain can't mask it).
    assert await repo.realized_pnl_today(source="PAPER") == pytest.approx(-40.0)
    # Scoped to DEMO sees only the virtual gain.
    assert await repo.realized_pnl_today(source="DEMO") == pytest.approx(500.0)
    # A list of sources works too.
    assert await repo.realized_pnl_today(
        source=["PAPER", "LIVE"]
    ) == pytest.approx(-40.0)


@pytest.mark.asyncio
async def test_list_closed_on_filters_by_day_and_status(db):
    """P.50.B3 — SQL-side replacement for list_recent(5000)+Python
    filter in the daily report scheduler."""
    from datetime import date as _date

    repo = TradesRepo(db)
    target = datetime(2026, 6, 10, 15, 30)
    await _insert_closed(repo, pnl=10.0, exit_dt=target)
    await _insert_closed(repo, pnl=20.0, exit_dt=target + timedelta(hours=1))
    # Different day → excluded.
    await _insert_closed(repo, pnl=99.0, exit_dt=target + timedelta(days=1))
    # OPEN trade → excluded.
    await repo.insert({
        "symbol": "NVDA", "side": "BUY", "entry_time": target,
        "entry_price": 100.0, "qty": 1, "status": "OPEN",
    })

    rows = await repo.list_closed_on(_date(2026, 6, 10))
    assert len(rows) == 2
    assert sorted(float(t.pnl) for t in rows) == [10.0, 20.0]
    assert await repo.list_closed_on(_date(2026, 6, 12)) == []


@pytest.mark.asyncio
async def test_list_by_ids_batch(db):
    """P.50.B4 — batch primary-key fetch for the orchestrator tick."""
    repo = TradesRepo(db)
    now = _naive_utc_now()
    a = await _insert_closed(repo, pnl=1.0, exit_dt=now)
    b = await _insert_closed(repo, pnl=2.0, exit_dt=now)
    rows = await repo.list_by_ids([a, b, 999_999])
    assert {t.id for t in rows} == {a, b}
    assert await repo.list_by_ids([]) == []


@pytest.mark.asyncio
async def test_et_day_boundary(db):
    """A trade closed just BEFORE today's ET midnight is excluded; just
    AFTER is included. (Columns are naive UTC; midnight ET = 04:00/05:00
    UTC depending on DST.)"""
    repo = TradesRepo(db)
    et = ZoneInfo("America/New_York")
    day_start_et = datetime.now(et).replace(hour=0, minute=0, second=0, microsecond=0)
    day_start_utc = day_start_et.astimezone(UTC).replace(tzinfo=None)

    await _insert_closed(repo, pnl=100.0, exit_dt=day_start_utc - timedelta(minutes=5))
    await _insert_closed(repo, pnl=7.0, exit_dt=day_start_utc + timedelta(minutes=5))
    assert await repo.realized_pnl_today() == pytest.approx(7.0)
