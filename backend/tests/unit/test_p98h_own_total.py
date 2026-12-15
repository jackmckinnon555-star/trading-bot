"""P.98 H — this system's own total, and the two endpoints the header reads.

Own total = own trades closed since this mode's baseline anchor (the moment the
whole-account total counts from) + the own book's open P/L now, pro-rated on a
shared symbol. When the open P/L can't be read the total is closed trades only
and says so (`own_total_partial`); when the book can't be read at all the
fields are null, never zero. The whole-account figures are unchanged.
"""
from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.db.models import TradeModel
from app.db.repos.trades_repo import TradesRepo
from app.modules.analytics.account_equity import BASELINE_MAP_KEY, account_snapshot
from app.modules.analytics.own_book_daily import summarize_own_closes

ANCHOR_ISO = "2026-09-08T12:00:00+00:00"
ANCHOR = datetime.fromisoformat(ANCHOR_ISO)


class _State:
    def __init__(self, store=None):
        self.store = dict(store or {})

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value):
        self.store[key] = value


def _map(entry: dict, mode: str = "PAPER") -> _State:
    return _State({BASELINE_MAP_KEY: {mode: entry}})


class _Broker:
    def __init__(self, *, equity=100_500.0, last_equity=100_400.0, positions=(),
                 positions_fail=False, account_fail=False):
        self._acct = SimpleNamespace(equity=equity, last_equity=last_equity)
        self._positions = [
            SimpleNamespace(symbol=s, qty=q, unrealized_pl=u) for s, q, u in positions
        ]
        self._positions_fail = positions_fail
        self._account_fail = account_fail

    async def get_account(self):
        if self._account_fail:
            raise RuntimeError("getaddrinfo failed")
        return self._acct

    async def list_positions(self):
        if self._positions_fail:
            raise RuntimeError("positions read failed")
        return self._positions


def _close(exit_time, pnl, reason="TARGET", entry_time=None):
    return SimpleNamespace(
        exit_time=exit_time, pnl=pnl, reason=reason,
        entry_time=entry_time or exit_time,
    )


class _Repo:
    """Own-book double: filters by `since` the way the real repo does."""

    def __init__(self, *, closes=(), open_rows=(), realized_today=0.0,
                 summary_fails=False):
        self._closes = list(closes)
        self._open = list(open_rows)
        self._realized_today = realized_today
        self._summary_fails = summary_fails
        self.summary_calls: list[tuple] = []

    async def realized_pnl_today(self, *, source=None):
        return self._realized_today

    async def list_open(self, *, source=None):
        return list(self._open)

    async def own_closed_summary_since(self, *, source, since=None):
        self.summary_calls.append((source, since))
        if self._summary_fails:
            raise RuntimeError("database is locked")
        cut = since.astimezone(UTC).replace(tzinfo=None) if since else None
        rows = [c for c in self._closes if cut is None or c.exit_time >= cut]
        return summarize_own_closes(rows, since=since)


class _EquityRepo:
    def __init__(self, last):
        self._last = last

    async def latest_account_equity(self, mode=None):
        return self._last


def _settings(mode="PAPER"):
    return SimpleNamespace(
        mode=mode, account_equity_baseline_default=100_000.0,
        demo_starting_equity=50_000.0,
    )


CLOSES = [
    _close(datetime(2026, 9, 7, 18, 0), 500.0),                        # before anchor
    _close(datetime(2026, 9, 9, 18, 0), 30.0),
    _close(datetime(2026, 9, 9, 18, 30), None),                         # unpriced
    _close(datetime(2026, 9, 10, 18, 0), -5.0, reason="STOP_EST",
           entry_time=datetime(2026, 9, 5, 14, 0)),                     # opened before
]
OPEN_ROWS = [
    SimpleNamespace(symbol="SPY", qty=50, entry_time=datetime(2026, 9, 1, 14, 0)),
    SimpleNamespace(symbol="QQQ", qty=5, entry_time=datetime(2026, 9, 9, 14, 0)),
]
POSITIONS = [
    ("SPY", 115, 230.0),    # another install holds 65 of these shares
    ("QQQ", 5, -30.0),
    ("TSLA", 10, 999.0),    # not this system's
]


@pytest.mark.asyncio
async def test_own_total_is_closes_since_the_anchor_plus_own_open_pnl():
    repo = _Repo(closes=CLOSES, open_rows=OPEN_ROWS, realized_today=12.0)
    snap = await account_snapshot(
        alpaca=_Broker(positions=POSITIONS),
        engine_state_repo=_map({"baseline": 100_000.0, "source": "broker_equity", "at": ANCHOR_ISO}),
        settings=_settings(),
        trades_repo=repo,
    )
    assert repo.summary_calls == [("PAPER", ANCHOR)]
    assert snap.own_realized_since == pytest.approx(25.0)       # 30 + (-5)
    assert snap.own_estimated_since == pytest.approx(-5.0)
    assert snap.own_unrealized_lifetime == pytest.approx(70.0)  # 230*50/115 - 30
    assert snap.own_total_pnl == pytest.approx(95.0)
    assert snap.own_total_partial is False
    assert snap.own_total_since == ANCHOR_ISO
    assert snap.own_total_anchor_source == "baseline_set"
    assert snap.own_closed_trades_since == 3
    assert snap.own_unpriced_closed_since == 1
    assert snap.own_estimated_closed_since == 1
    # One closed trade and one open position were opened before the anchor.
    assert snap.own_entered_before_since == 2
    # No session marks yet today → today counts the full open P/L.
    assert snap.today_unrealized_basis == "lifetime_no_session_marks"
    # The whole-account figures are untouched.
    assert snap.total_pnl == pytest.approx(500.0)
    assert snap.today_pnl == pytest.approx(100.0)
    assert snap.bot_today == pytest.approx(12.0 + 70.0)


@pytest.mark.asyncio
async def test_a_reset_anchor_is_labelled_as_the_operators_reset():
    snap = await account_snapshot(
        alpaca=_Broker(),
        engine_state_repo=_map({"baseline": 100_000.0, "source": "operator_reset",
                                "at": ANCHOR_ISO, "reset": True}),
        settings=_settings(),
        trades_repo=_Repo(closes=CLOSES),
    )
    assert snap.own_total_anchor_source == "operator_reset"
    assert snap.today_unrealized_basis == "no_open_positions"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "entry",
    [
        {"baseline": 100_000.0, "source": "config_default", "at": ANCHOR_ISO},
        {"baseline": 92_620.22, "source": "legacy_migrated", "at": ANCHOR_ISO},
        {"baseline": 100_000.0, "at": ANCHOR_ISO},
    ],
)
async def test_an_anchor_that_only_records_the_baseline_is_not_called_its_start(entry):
    # A config-default or legacy-migrated entry's `at` is when this app first
    # recorded the baseline, not when the whole-account total starts counting.
    snap = await account_snapshot(
        alpaca=_Broker(),
        engine_state_repo=_map(entry),
        settings=_settings(),
        trades_repo=_Repo(closes=CLOSES),
    )
    assert snap.own_total_since == ANCHOR_ISO
    assert snap.own_total_anchor_source == "baseline_recorded"


@pytest.mark.asyncio
async def test_no_anchor_stamp_counts_all_time_and_says_so():
    repo = _Repo(closes=CLOSES)
    snap = await account_snapshot(
        alpaca=_Broker(),
        engine_state_repo=_map({"baseline": 100_000.0}),
        settings=_settings(),
        trades_repo=repo,
    )
    assert repo.summary_calls == [("PAPER", None)]
    assert snap.own_total_since is None
    assert snap.own_total_anchor_source == "all_time"
    assert snap.own_realized_since == pytest.approx(525.0)


@pytest.mark.asyncio
async def test_unreadable_open_positions_make_the_total_closed_trades_only():
    snap = await account_snapshot(
        alpaca=_Broker(positions_fail=True),
        engine_state_repo=_map({"baseline": 100_000.0, "at": ANCHOR_ISO}),
        settings=_settings(),
        trades_repo=_Repo(closes=CLOSES, open_rows=OPEN_ROWS),
    )
    assert snap.own_total_partial is True
    assert snap.own_unrealized_lifetime is None
    assert snap.own_total_pnl == pytest.approx(25.0)
    assert snap.today_unrealized_basis == "unavailable"


@pytest.mark.asyncio
async def test_broker_down_with_open_positions_is_partial():
    snap = await account_snapshot(
        alpaca=_Broker(account_fail=True),
        engine_state_repo=_map({"baseline": 100_000.0, "at": ANCHOR_ISO}),
        settings=_settings(),
        trades_repo=_Repo(closes=CLOSES, open_rows=OPEN_ROWS),
        equity_curve_repo=_EquityRepo((101_000.0, datetime(2026, 9, 11, 13, 0, tzinfo=UTC))),
    )
    assert snap.stale is True
    assert snap.own_total_partial is True
    assert snap.own_total_pnl == pytest.approx(25.0)
    assert snap.today_unrealized_basis == "unavailable"
    # Only the closed trade opened before the anchor: the open positions' P/L
    # is not in a partial figure, so they are not "in this figure" either.
    assert snap.own_entered_before_since == 1


@pytest.mark.asyncio
async def test_broker_down_with_an_empty_own_book_is_complete():
    snap = await account_snapshot(
        alpaca=_Broker(account_fail=True),
        engine_state_repo=_map({"baseline": 100_000.0, "at": ANCHOR_ISO}),
        settings=_settings(),
        trades_repo=_Repo(closes=CLOSES, open_rows=()),
        equity_curve_repo=_EquityRepo((101_000.0, None)),
    )
    assert snap.own_total_partial is False
    assert snap.own_unrealized_lifetime == 0.0
    assert snap.own_total_pnl == pytest.approx(25.0)


@pytest.mark.asyncio
async def test_no_broker_and_no_snapshot_still_reports_the_own_closes():
    snap = await account_snapshot(
        alpaca=None,
        engine_state_repo=_map({"baseline": 100_000.0, "at": ANCHOR_ISO}),
        settings=_settings(),
        trades_repo=_Repo(closes=CLOSES),
    )
    assert snap.available is False
    assert snap.own_total_pnl == pytest.approx(25.0)
    assert snap.own_total_partial is True


@pytest.mark.asyncio
async def test_an_unreadable_book_is_null_never_zero():
    snap = await account_snapshot(
        alpaca=_Broker(),
        engine_state_repo=_map({"baseline": 100_000.0, "at": ANCHOR_ISO}),
        settings=_settings(),
        trades_repo=_Repo(closes=CLOSES, summary_fails=True),
    )
    assert snap.own_total_pnl is None
    assert snap.own_realized_since is None


@pytest.mark.asyncio
async def test_a_repo_without_own_book_reads_leaves_the_fields_null():
    class _Legacy:
        async def realized_pnl_today(self, *, source=None):
            return 0.0

        async def list_open(self, *, source=None):
            return []

    snap = await account_snapshot(
        alpaca=_Broker(),
        engine_state_repo=_map({"baseline": 100_000.0, "at": ANCHOR_ISO}),
        settings=_settings(),
        trades_repo=_Legacy(),
    )
    assert snap.own_total_pnl is None
    assert snap.session_date_et == datetime.now(ZoneInfo("America/New_York")).date().isoformat()


@pytest.mark.asyncio
async def test_the_own_book_is_the_current_modes_book():
    repo = _Repo(closes=CLOSES)
    await account_snapshot(
        alpaca=_Broker(),
        engine_state_repo=_map({"baseline": 50_000.0, "at": ANCHOR_ISO}, mode="DEMO"),
        settings=_settings("DEMO"),
        trades_repo=repo,
    )
    assert repo.summary_calls[0][0] == "DEMO"


# ─────────────────────────────── endpoints ───────────────────────────────


def _app(*, trades_repo, state=None, alpaca=None, mode="PAPER") -> FastAPI:
    from app.api.analytics_stats import router

    a = FastAPI()
    a.include_router(router)
    a.state.settings = _settings(mode)
    a.state.trades_repo = trades_repo
    a.state.engine_state_repo = state
    a.state.alpaca = alpaca
    return a


async def _get(app: FastAPI, url: str):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        return await c.get(url)


@pytest.fixture
def friday(monkeypatch):
    from app.modules.executor import live_trading_lock

    monkeypatch.setattr(live_trading_lock, "et_today", lambda: date(2026, 9, 11))


async def _add(db, **kw):
    row = dict(
        symbol="AAPL", side="BUY", entry_time=datetime(2026, 9, 10, 14, 0),
        entry_price=100.0, qty=10, status="CLOSED", source="PAPER",
        exit_time=datetime(2026, 9, 10, 18, 0), exit_price=101.2, pnl=12.0,
        reason="TARGET",
    )
    row.update(kw)
    async with db.session() as s:
        s.add(TradeModel(**row))
        await s.commit()


@pytest.mark.asyncio
async def test_own_daily_endpoint_buckets_only_this_systems_closes(db, friday):
    await _add(db)
    await _add(db, source="RECONCILED", pnl=700.0)
    await _add(db, source="LIVE", pnl=900.0)
    r = await _get(_app(trades_repo=TradesRepo(db)), "/api/analytics/own-daily-pnl?sessions=5")
    assert r.status_code == 200
    body = r.json()
    assert body["available"] is True
    assert body["mode"] == "PAPER"
    assert [d["date"] for d in body["days"]] == [
        "2026-09-07", "2026-09-08", "2026-09-09", "2026-09-10", "2026-09-11",
    ]
    days = {d["date"]: d for d in body["days"]}
    assert days["2026-09-10"]["realized"] == 12.0
    assert days["2026-09-11"]["is_today"] is True
    assert "total" not in body


@pytest.mark.asyncio
@pytest.mark.parametrize(("asked", "served"), [(1, 5), (999, 60)])
async def test_own_daily_endpoint_clamps_sessions(db, friday, asked, served):
    r = await _get(_app(trades_repo=TradesRepo(db)), f"/api/analytics/own-daily-pnl?sessions={asked}")
    body = r.json()
    assert body["sessions"] == served
    assert len(body["days"]) == served


@pytest.mark.asyncio
async def test_own_daily_endpoint_is_unavailable_without_a_trade_store(friday):
    body = (await _get(_app(trades_repo=None), "/api/analytics/own-daily-pnl")).json()
    assert body["available"] is False
    assert body["reason"] == "no_trade_store"
    assert body["days"] == []


@pytest.mark.asyncio
async def test_own_daily_endpoint_reports_a_read_failure_instead_of_erroring(friday):
    class _Broken:
        async def own_closed_rows_since(self, *, source, since=None):
            raise RuntimeError("database is locked")

    r = await _get(_app(trades_repo=_Broken()), "/api/analytics/own-daily-pnl")
    assert r.status_code == 200
    assert r.json()["available"] is False
    assert r.json()["reason"] == "read_failed"


@pytest.mark.asyncio
async def test_account_endpoint_carries_the_own_total_fields():
    app = _app(
        trades_repo=_Repo(closes=CLOSES, open_rows=OPEN_ROWS),
        state=_map({"baseline": 100_000.0, "at": ANCHOR_ISO}),
        alpaca=_Broker(positions=POSITIONS),
    )
    body = (await _get(app, "/api/analytics/account")).json()
    assert body["own_total_pnl"] == pytest.approx(95.0)
    assert body["own_total_partial"] is False
    assert body["own_total_since"] == ANCHOR_ISO
    for key in (
        "own_realized_since", "own_estimated_since", "own_unrealized_lifetime",
        "own_total_anchor_source", "own_closed_trades_since",
        "own_unpriced_closed_since", "own_estimated_closed_since",
        "own_entered_before_since", "session_date_et", "today_unrealized_basis",
    ):
        assert key in body
    # The whole-account headline is unchanged.
    assert body["total_pnl"] == pytest.approx(500.0)


@pytest.mark.asyncio
async def test_the_daily_bars_use_the_same_anchor_as_the_total(db, friday):
    # P.99 UPG-2 — the bars mute exactly the days the total leaves out.
    await _add(
        db, entry_time=datetime(2026, 9, 7, 14, 0),
        exit_time=datetime(2026, 9, 7, 18, 0), pnl=-900.0,
    )  # Monday, before the anchor
    await _add(db)  # Thursday, after it
    state = _map({"baseline": 100_000.0, "source": "operator_reset",
                  "at": ANCHOR_ISO, "reset": True})
    daily = (await _get(
        _app(trades_repo=TradesRepo(db), state=state),
        "/api/analytics/own-daily-pnl?sessions=5",
    )).json()
    account = (await _get(
        _app(trades_repo=_Repo(), state=state, alpaca=_Broker()),
        "/api/analytics/account",
    )).json()
    assert daily["anchor_utc"] == account["own_total_since"] == ANCHOR_ISO
    assert daily["anchor_source"] == account["own_total_anchor_source"] == "operator_reset"
    days = {d["date"]: d for d in daily["days"]}
    assert days["2026-09-07"]["before_anchor"] is True
    assert days["2026-09-07"]["realized"] == -900.0   # still reported, just muted
    assert days["2026-09-08"]["contains_anchor"] is True  # 08:00 EDT Tuesday
    assert days["2026-09-10"]["before_anchor"] is False
    assert days["2026-09-10"]["realized"] == 12.0


@pytest.mark.asyncio
async def test_the_daily_bars_are_unanchored_without_a_baseline_stamp(db, friday):
    await _add(db)
    daily = (await _get(
        _app(trades_repo=TradesRepo(db), state=_map({"baseline": 100_000.0})),
        "/api/analytics/own-daily-pnl?sessions=5",
    )).json()
    assert daily["anchor_utc"] is None
    assert daily["anchor_source"] == "all_time"
    assert not any(d["before_anchor"] or d["contains_anchor"] for d in daily["days"])
