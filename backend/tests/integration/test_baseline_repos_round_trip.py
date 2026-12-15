"""BaselineBookRepo + BaselineTradeRepo round-trip (P.41.H Phase A)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.db.repos.baseline_book_repo import BaselineBookRepo
from app.db.repos.baseline_report_repo import BaselineReportRepo
from app.db.repos.baseline_trade_repo import BaselineTradeRepo


@pytest.mark.asyncio
async def test_book_open_is_idempotent(db):
    repo = BaselineBookRepo(db)
    first = await repo.open_book(
        strategy_id="MOMENTUM_V2", starting_equity=10_000.0,
    )
    second = await repo.open_book(
        strategy_id="MOMENTUM_V2", starting_equity=10_000.0,
    )
    assert first == second
    rows = await repo.list_open()
    assert len(rows) == 1
    assert rows[0].strategy_id == "MOMENTUM_V2"
    assert rows[0].starting_equity == 10_000.0
    assert rows[0].current_equity == 10_000.0


@pytest.mark.asyncio
async def test_update_equity_and_close(db):
    repo = BaselineBookRepo(db)
    book_id = await repo.open_book(
        strategy_id="CALENDAR_SEASONALITY", starting_equity=10_000.0,
    )
    await repo.update_equity(book_id, 10_350.20)
    state = await repo.state()
    assert len(state) == 1
    row = state[0]
    assert row["strategy_id"] == "CALENDAR_SEASONALITY"
    assert row["current_equity"] == pytest.approx(10_350.20)
    assert row["pnl"] == pytest.approx(350.20)

    await repo.close_book(book_id)
    assert await repo.get_open(strategy_id="CALENDAR_SEASONALITY") is None


@pytest.mark.asyncio
async def test_trade_round_trip(db):
    book_repo = BaselineBookRepo(db)
    trade_repo = BaselineTradeRepo(db)
    book_id = await book_repo.open_book(
        strategy_id="MOMENTUM_V2", starting_equity=10_000.0,
    )
    now = datetime.now(UTC).replace(tzinfo=None)

    trade_id = await trade_repo.insert({
        "book_id": book_id,
        "strategy_id": "MOMENTUM_V2",
        "symbol": "AAPL",
        "side": "BUY",
        "entry_time": now,
        "entry_price": 195.40,
        "qty": 10,
        "status": "OPEN",
        "expected_edge_dollars": 24.50,
        "expected_costs_dollars": 8.20,
        "cost_drag_bps": 9.4,
        "regime_at_entry": "BULL",
    })
    assert trade_id > 0

    open_rows = await trade_repo.list_for_book(book_id)
    assert len(open_rows) == 1
    assert open_rows[0].symbol == "AAPL"
    assert open_rows[0].status == "OPEN"

    await trade_repo.mark_closed(
        trade_id,
        exit_time=now + timedelta(minutes=30),
        exit_price=197.50,
        pnl=21.00,
        pnl_pct=0.0107,
        reason="TARGET",
    )
    closed = await trade_repo.get(trade_id)
    assert closed is not None
    assert closed.status == "CLOSED"
    assert closed.pnl == pytest.approx(21.00)


@pytest.mark.asyncio
async def test_closed_pnls_by_strategy_groups_in_one_query(db):
    # P.62 — the conviction evaluator's grouped baseline fetch: returns
    # {strategy_id: [pnl, …]} for CLOSED, pnl-bearing trades; skips OPEN +
    # honors the `since` window.
    book_repo = BaselineBookRepo(db)
    trade_repo = BaselineTradeRepo(db)
    now = datetime.now(UTC).replace(tzinfo=None)

    async def _closed(sid, *, pnl, entry):
        book_id = await book_repo.open_book(
            strategy_id=sid, starting_equity=10_000.0,
        )
        tid = await trade_repo.insert({
            "book_id": book_id, "strategy_id": sid, "symbol": "AAPL",
            "side": "BUY", "entry_time": entry, "entry_price": 100.0,
            "qty": 10, "status": "OPEN",
        })
        await trade_repo.mark_closed(
            tid, exit_time=entry + timedelta(minutes=30),
            exit_price=100.0 + pnl / 10, pnl=pnl, pnl_pct=0.01, reason="TARGET",
        )

    await _closed("RSI2_REVERSION", pnl=5.0, entry=now)
    await _closed("RSI2_REVERSION", pnl=-2.0, entry=now - timedelta(days=1))
    await _closed("DONCHIAN_SWING", pnl=3.0, entry=now)
    # An OPEN trade must NOT appear.
    open_book = await book_repo.open_book(
        strategy_id="DONCHIAN_SWING", starting_equity=10_000.0,
    )
    await trade_repo.insert({
        "book_id": open_book, "strategy_id": "DONCHIAN_SWING", "symbol": "MSFT",
        "side": "BUY", "entry_time": now, "entry_price": 1.0, "qty": 1,
        "status": "OPEN",
    })
    # An old CLOSED trade outside the `since` window must be excluded.
    await _closed("RSI2_REVERSION", pnl=99.0, entry=now - timedelta(days=400))

    groups = await trade_repo.closed_pnls_by_strategy(
        since=now - timedelta(days=180)
    )
    assert sorted(groups["RSI2_REVERSION"]) == [-2.0, 5.0]  # not the 99.0
    assert groups["DONCHIAN_SWING"] == [3.0]  # the OPEN MSFT excluded

    # P.77.B1 — the same query fills `collect_spans` with each strategy's
    # (min_exit, max_exit) record bounds, over the SAME filtered row set.
    spans: dict = {}
    groups2 = await trade_repo.closed_pnls_by_strategy(
        since=now - timedelta(days=180), collect_spans=spans
    )
    assert groups2 == groups  # return shape unchanged by the out-param
    lo, hi = spans["RSI2_REVERSION"]
    # exits are entry+30min; the two in-window RSI2 rows are ~1 day apart.
    assert (hi - lo) == timedelta(days=1)
    assert spans["DONCHIAN_SWING"][0] == spans["DONCHIAN_SWING"][1]


@pytest.mark.asyncio
async def test_orphaned_open_trades_are_canceled(db):
    book_repo = BaselineBookRepo(db)
    trade_repo = BaselineTradeRepo(db)
    book_id = await book_repo.open_book(
        strategy_id="MOMENTUM_V2", starting_equity=10_000.0,
    )
    now = datetime.now(UTC).replace(tzinfo=None)
    await trade_repo.insert({
        "book_id": book_id,
        "strategy_id": "MOMENTUM_V2",
        "symbol": "AAPL",
        "side": "BUY",
        "entry_time": now,
        "entry_price": 195.40,
        "qty": 10,
        "status": "OPEN",
    })
    n = await trade_repo.mark_orphaned_open_as_canceled()
    assert n == 1


@pytest.mark.asyncio
async def test_report_upsert(db):
    repo = BaselineReportRepo(db)
    payload_v1 = {"strategies": [{"id": "MOMENTUM_V2", "pnl": 42.0}]}
    rid1 = await repo.upsert(
        iso_week="2026-W19",
        week_start=datetime(2026, 5, 4).date(),
        week_end=datetime(2026, 5, 10).date(),
        payload=payload_v1,
    )
    # Re-upsert same week with new payload should NOT create a new row.
    payload_v2 = {"strategies": [{"id": "MOMENTUM_V2", "pnl": 50.0}]}
    rid2 = await repo.upsert(
        iso_week="2026-W19",
        week_start=datetime(2026, 5, 4).date(),
        week_end=datetime(2026, 5, 10).date(),
        payload=payload_v2,
    )
    assert rid1 == rid2

    fetched = await repo.get_by_week("2026-W19")
    assert fetched is not None
    import json
    parsed = json.loads(fetched.payload_json)
    assert parsed["strategies"][0]["pnl"] == 50.0  # latest wins

    recent = await repo.list_recent(limit=10)
    assert len(recent) == 1
