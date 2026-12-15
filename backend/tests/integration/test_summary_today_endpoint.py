"""P.63.B — GET /api/summary/today live EOD-style digest.

Built on demand from today's CLOSED trades so the dashboard's daily summary
card is populated mid-session (before the 16:05-ET persisted report exists).

P.99 — scoped to THIS system's own book (`source` is the current mode) on the
America/New_York trading day. Another mode's rows and other installs' fills
(RECONCILED) are not this system's day.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.api.reports import summary_today
from app.db.repos.trades_repo import TradesRepo
from app.modules.analytics.own_book_daily import et_midnight_utc_naive

FRI = date(2026, 9, 11)
NOON_ET = datetime(2026, 9, 11, 16, 0)  # 12:00 EDT, stored as naive UTC


def _request(mode: str = "PAPER"):
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(settings=SimpleNamespace(mode=mode)))
    )


@pytest.fixture
def friday(monkeypatch):
    from app.modules.executor import live_trading_lock

    monkeypatch.setattr(live_trading_lock, "et_today", lambda: FRI)


async def _insert_closed(repo, *, symbol, pnl, exit_dt, source="PAPER"):
    tid = await repo.insert({
        "symbol": symbol,
        "side": "BUY",
        "entry_time": exit_dt - timedelta(hours=1),
        "entry_price": 100.0,
        "qty": 1,
        "status": "OPEN",
        "source": source,
    })
    await repo.mark_closed(
        tid,
        exit_time=exit_dt,
        exit_price=100.0 + pnl,
        pnl=pnl,
        pnl_pct=pnl / 100.0,
        reason="TARGET" if pnl > 0 else "STOP",
    )


@pytest.mark.asyncio
async def test_summary_today_with_trades(db, friday):
    repo = TradesRepo(db)
    await _insert_closed(repo, symbol="AAPL", pnl=620.0, exit_dt=NOON_ET)
    await _insert_closed(repo, symbol="MSFT", pnl=-140.0, exit_dt=NOON_ET)

    body = await summary_today(request=_request("PAPER"), db=db)
    assert body["date"] == "2026-09-11"
    assert body["mode"] == "PAPER"
    assert body["scope"] == "own_book"
    assert body["trades"] == 2
    assert body["wins"] == 1 and body["losses"] == 1
    assert body["total_pnl"] == pytest.approx(480.0)
    assert body["symbols"] == 2
    assert body["best"]["symbol"] == "AAPL"
    assert body["worst"]["symbol"] == "MSFT"
    assert "net +$480.00" in body["narrative"]
    assert "Best AAPL +$620.00" in body["narrative"]
    assert "Worst MSFT −$140.00" in body["narrative"]


@pytest.mark.asyncio
async def test_summary_today_no_trades(db, friday):
    body = await summary_today(request=_request("PAPER"), db=db)
    assert body["trades"] == 0
    assert body["best"] is None and body["worst"] is None
    assert body["narrative"] == "No closed trades yet today."


@pytest.mark.asyncio
async def test_summary_counts_only_this_systems_book(db, friday):
    repo = TradesRepo(db)
    await _insert_closed(repo, symbol="SPY", pnl=10.0, exit_dt=NOON_ET, source="DEMO")
    await _insert_closed(repo, symbol="QQQ", pnl=500.0, exit_dt=NOON_ET, source="PAPER")
    await _insert_closed(repo, symbol="IWM", pnl=300.0, exit_dt=NOON_ET, source="RECONCILED")

    body = await summary_today(request=_request("DEMO"), db=db)
    assert body["mode"] == "DEMO"
    assert body["trades"] == 1
    assert body["total_pnl"] == pytest.approx(10.0)
    assert body["best"]["symbol"] == "SPY"


@pytest.mark.asyncio
async def test_summary_uses_the_new_york_trading_day(db, friday):
    repo = TradesRepo(db)
    midnight = et_midnight_utc_naive(FRI)  # 04:00Z
    await _insert_closed(
        repo, symbol="AAPL", pnl=-7.0, exit_dt=midnight - timedelta(minutes=1)
    )  # 23:59 EDT Thursday
    await _insert_closed(
        repo, symbol="MSFT", pnl=4.0, exit_dt=midnight + timedelta(minutes=1)
    )  # 00:01 EDT Friday

    body = await summary_today(request=_request("PAPER"), db=db)
    assert body["trades"] == 1
    assert body["total_pnl"] == pytest.approx(4.0)


@pytest.mark.asyncio
async def test_summary_without_a_known_mode_reads_nothing(db, friday):
    repo = TradesRepo(db)
    await _insert_closed(repo, symbol="AAPL", pnl=9.0, exit_dt=NOON_ET)

    body = await summary_today(request=_request(""), db=db)
    assert body["mode"] is None
    assert body["trades"] == 0
