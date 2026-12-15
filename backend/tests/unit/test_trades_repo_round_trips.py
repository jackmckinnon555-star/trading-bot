"""P.91 Batch 3 — `TradesRepo.count_same_day_round_trips`.

The own-book PDT fallback (used ONLY when the broker's `daytrade_count` is
unavailable): CLOSED rows whose entry AND exit fall on the same ET calendar
day within the trailing N business days, scoped by `source`. It is a floor
(this install's own round trips), never a ceiling — the broker's counter is
the authority when present.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.db.repos.trades_repo import TradesRepo

ET = ZoneInfo("America/New_York")


def _et_to_naive_utc(dt_et: datetime) -> datetime:
    return dt_et.astimezone(UTC).replace(tzinfo=None)


def _et(days_ago: int, hour: int, minute: int = 0) -> datetime:
    """An aware ET datetime `days_ago` calendar days back at hour:minute."""
    d = (datetime.now(ET) - timedelta(days=days_ago)).replace(
        hour=hour, minute=minute, second=0, microsecond=0
    )
    return d


async def _insert(repo: TradesRepo, *, entry_et: datetime, exit_et: datetime | None,
                  source: str = "LIVE", status: str = "CLOSED") -> int:
    tid = await repo.insert({
        "symbol": "AAPL", "side": "BUY",
        "entry_time": _et_to_naive_utc(entry_et), "entry_price": 100.0,
        "qty": 1, "status": "OPEN", "source": source,
    })
    if exit_et is not None and status == "CLOSED":
        await repo.mark_closed(
            tid, exit_time=_et_to_naive_utc(exit_et), exit_price=101.0,
            pnl=1.0, pnl_pct=0.01, reason="TARGET",
        )
    return tid


@pytest.mark.asyncio
async def test_counts_only_same_et_day_closed_live_rows(db):
    repo = TradesRepo(db)
    # today: two same-day round trips (LIVE)
    await _insert(repo, entry_et=_et(0, 10), exit_et=_et(0, 11))
    await _insert(repo, entry_et=_et(0, 12), exit_et=_et(0, 15, 30))
    # today: a multi-day hold that closed today (entered yesterday) → NOT a day trade
    await _insert(repo, entry_et=_et(1, 14), exit_et=_et(0, 10))
    # today: still OPEN → not counted
    await _insert(repo, entry_et=_et(0, 13), exit_et=None, status="OPEN")
    # today: a PAPER same-day round trip → excluded by source
    await _insert(repo, entry_et=_et(0, 10), exit_et=_et(0, 11), source="PAPER")
    assert await repo.count_same_day_round_trips(days=5, source="LIVE") == 2
    # any source
    assert await repo.count_same_day_round_trips(days=5, source=None) == 3
    # a single-day window still sees today's
    assert await repo.count_same_day_round_trips(days=1, source="LIVE") == 2


@pytest.mark.asyncio
async def test_window_excludes_round_trips_older_than_the_business_days(db):
    repo = TradesRepo(db)
    # 20 calendar days ago (well outside 5 business days): excluded
    await _insert(repo, entry_et=_et(20, 10), exit_et=_et(20, 11))
    # 2 calendar days ago: inside the window on any weekday-count reading
    # only if it is a business day; entering it 1 day back is safer for the
    # weekend edge, so use yesterday.
    await _insert(repo, entry_et=_et(1, 10), exit_et=_et(1, 11))
    n = await repo.count_same_day_round_trips(days=5, source="LIVE")
    assert n == 1


@pytest.mark.asyncio
async def test_empty_book_is_zero(db):
    repo = TradesRepo(db)
    assert await repo.count_same_day_round_trips() == 0
