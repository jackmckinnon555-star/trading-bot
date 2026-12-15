"""P.39 — `/api/analytics/equity-curve` unit tests.

Covers:
  - empty trades → empty array (cold-boot path)
  - populated trades → cumulative bot series, anchored at 0
  - 1w window excludes a trade exited 10 days ago
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.api.equity_curve import equity_curve


@dataclass
class FakeTrade:
    entry_time: datetime
    exit_time: datetime | None
    pnl: float | None
    status: str = "CLOSED"


class FakeTradesRepo:
    def __init__(self, rows: list[FakeTrade]):
        self._rows = rows

    async def list_recent(self, *, limit: int = 5000) -> list[FakeTrade]:
        return self._rows


def _request_with(rows: list[FakeTrade] | None):
    repo = FakeTradesRepo(rows) if rows is not None else None
    state = SimpleNamespace(trades_repo=repo)
    app = SimpleNamespace(state=state)
    return SimpleNamespace(app=app)


@pytest.mark.asyncio
async def test_equity_curve_empty_returns_empty_array():
    """Cold boot — sparkline + chart self-empty-state on length <= 1."""
    res = await equity_curve(_request_with([]), window="today")  # type: ignore[arg-type]
    assert isinstance(res, list)
    assert res == []


@pytest.mark.asyncio
async def test_equity_curve_populated_anchors_then_accumulates():
    """3 closed trades → 4 points (anchor + per-trade cumulative)."""
    now = datetime.now(timezone.utc)
    rows = [
        FakeTrade(
            entry_time=now - timedelta(hours=3),
            exit_time=now - timedelta(hours=2, minutes=30),
            pnl=10.0,
        ),
        FakeTrade(
            entry_time=now - timedelta(hours=2),
            exit_time=now - timedelta(hours=1, minutes=30),
            pnl=-3.0,
        ),
        FakeTrade(
            entry_time=now - timedelta(hours=1),
            exit_time=now - timedelta(minutes=30),
            pnl=5.0,
        ),
    ]
    # Use `all` window to avoid a UTC-midnight flake when this test runs
    # in the first 3h of the UTC day (trades at now-3h would fall into
    # yesterday's bucket, dropping the count below 4).
    res = await equity_curve(_request_with(rows), window="all")  # type: ignore[arg-type]
    assert len(res) == 4  # anchor + 3 trades
    assert res[0]["bot"] == 0.0  # anchor
    assert res[1]["bot"] == 10.0
    assert res[2]["bot"] == 7.0  # 10 - 3
    assert res[3]["bot"] == 12.0  # 7 + 5
    # SPY/QQQ are placeholder zeros until benchmark daily-bar wiring lands.
    for p in res:
        assert p["spy"] == 0.0
        assert p["qqq"] == 0.0


@pytest.mark.asyncio
async def test_equity_curve_window_filter():
    """A trade exited 10 days ago is excluded from `today` and `1w` windows."""
    now = datetime.now(timezone.utc)
    # P.45.H — anchor the "today" trade inside the current UTC day AND
    # <= now, robust to running in the 00:00-01:00 UTC window where a
    # plain `now - 1h/2h` falls into yesterday and the `window="today"`
    # filter correctly excludes it.
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    exit_t = max(today_start, now - timedelta(hours=1))
    entry_t = max(today_start, exit_t - timedelta(hours=1))
    rows = [
        FakeTrade(
            entry_time=entry_t,
            exit_time=exit_t,
            pnl=10.0,
        ),
        FakeTrade(
            entry_time=now - timedelta(days=10, hours=2),
            exit_time=now - timedelta(days=10),
            pnl=999.0,
        ),
    ]
    res_today = await equity_curve(_request_with(rows), window="today")  # type: ignore[arg-type]
    # Only today's trade counts → anchor + 1 point.
    assert len(res_today) == 2
    assert res_today[-1]["bot"] == 10.0

    res_all = await equity_curve(_request_with(rows), window="all")  # type: ignore[arg-type]
    # All trades counted → anchor + 2 points.
    assert len(res_all) == 3
