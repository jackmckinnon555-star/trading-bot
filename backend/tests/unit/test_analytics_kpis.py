"""P.39 — `/api/analytics/kpis` unit tests.

Covers:
  - empty trades_repo → zeroed-out Kpis shape (cold-boot path)
  - populated trades → win_rate / profit_factor / avg_win / avg_loss correct
  - 1w window excludes a trade entered 10 days ago
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.api.analytics_stats import kpis


@dataclass
class FakeTrade:
    entry_time: datetime
    pnl: float | None
    status: str = "CLOSED"
    slippage_bps: float | None = None
    signal_tags: list[str] | None = None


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
async def test_kpis_empty_returns_zeroed_shape():
    """Fresh DB / no trades_repo → every field is 0; UI renders cleanly."""
    res = await kpis(_request_with([]), window="today")  # type: ignore[arg-type]
    assert res["trades"] == 0
    assert res["wins"] == 0
    assert res["losses"] == 0
    assert res["win_rate"] == 0.0
    assert res["total_pnl"] == 0.0
    assert res["profit_factor"] == 0.0
    assert res["sharpe"] == 0.0
    assert res["max_drawdown_pct"] == 0.0
    assert res["avg_slippage_bps"] == 0.0


@pytest.mark.asyncio
async def test_kpis_populated_aggregates_correctly():
    """5 wins ($+10 each) + 3 losses ($-5 each) → win_rate=0.625, PF=20/15=1.333."""
    now = datetime.now(timezone.utc)
    # P.45.H — a timestamp guaranteed inside the current UTC day AND
    # <= now, even when the suite runs in the 00:00-01:00 UTC window
    # (a plain `now - 1h` falls into *yesterday* there and the
    # `window="today"` filter correctly excludes it).
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    today_anchor = max(today_start, now - timedelta(hours=1))
    rows: list[FakeTrade] = []
    for _ in range(5):
        rows.append(FakeTrade(entry_time=today_anchor, pnl=10.0))
    for _ in range(3):
        rows.append(FakeTrade(entry_time=today_anchor, pnl=-5.0))

    res = await kpis(_request_with(rows), window="today")  # type: ignore[arg-type]
    assert res["trades"] == 8
    assert res["wins"] == 5
    assert res["losses"] == 3
    assert abs(res["win_rate"] - 0.625) < 1e-6
    assert abs(res["total_pnl"] - 35.0) < 1e-6  # 50 - 15
    assert abs(res["realized_pnl"] - 35.0) < 1e-6
    assert abs(res["avg_win"] - 10.0) < 1e-6
    assert abs(res["avg_loss"] - (-5.0)) < 1e-6
    assert abs(res["profit_factor"] - (50.0 / 15.0)) < 1e-6


@pytest.mark.asyncio
async def test_kpis_window_filter_excludes_old_trades():
    """A trade 10 days old must NOT be counted under window='today'."""
    now = datetime.now(timezone.utc)
    # P.45.H — see note in test_kpis_populated_aggregates_correctly.
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    today_anchor = max(today_start, now - timedelta(hours=1))
    rows = [
        FakeTrade(entry_time=today_anchor, pnl=10.0),  # in today
        FakeTrade(entry_time=now - timedelta(days=10), pnl=999.0),  # excluded
    ]
    res_today = await kpis(_request_with(rows), window="today")  # type: ignore[arg-type]
    assert res_today["trades"] == 1
    assert res_today["realized_pnl"] == 10.0

    # `1w` window excludes the 10d trade too.
    res_1w = await kpis(_request_with(rows), window="1w")  # type: ignore[arg-type]
    assert res_1w["trades"] == 1

    # `all` window includes everything.
    res_all = await kpis(_request_with(rows), window="all")  # type: ignore[arg-type]
    assert res_all["trades"] == 2
