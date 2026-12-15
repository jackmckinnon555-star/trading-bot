"""P.97 A5 — multi-day baseline persistence across restarts.

The BaselineBroker's state is memory-only, and BaselineRunner.warmup()
used to orphan-cancel EVERY open baseline_trades row from a prior
process — so a 7-day TURN_OF_MONTH virtual hold could not survive a
restart-prone PC (4 CANCELED / 0 CLOSED rows forever; the conviction
gate could never see a completed trade).

P.97 A5: the runner persists the broker's open-order export (plus its
order→trade / order→book maps) to engine_state after every entry/exit
fill, and warmup RESTORES those orders before running a now-TARGETED
orphan cancel (only rows that could not be reconstructed are
cancelled).

These tests exercise the real runner + real broker + real repos against
the unit-test DB, with a JSON-round-tripping engine_state fake so any
non-JSON-safe value in the persisted payload fails loudly.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from app.db.repos.baseline_book_repo import BaselineBookRepo
from app.db.repos.baseline_trade_repo import BaselineTradeRepo
from app.modules.baseline.book_manager import BookManager
from app.modules.baseline.runner import BaselineRunner
from app.modules.market_data.baseline_broker import BaselineBroker
from app.modules.market_data.models import BracketRequest


class _FakeEngineState:
    """engine_state stand-in that round-trips values through JSON, so a
    non-serializable payload (e.g. a raw datetime) fails the test the
    same way it would fail real persistence."""

    def __init__(self) -> None:
        self.data: dict[str, Any] = {}

    async def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    async def set(self, key: str, value: Any) -> None:
        self.data[key] = json.loads(json.dumps(value))


def _build_runner(db, store: _FakeEngineState):
    """Fresh runner + fresh (memory-empty) broker over the SAME db+store —
    building twice with the same args simulates a process restart."""
    book_repo = BaselineBookRepo(db)
    trade_repo = BaselineTradeRepo(db)
    broker = BaselineBroker(slippage_bps=0.0)
    book_manager = BookManager(
        book_repo=book_repo,
        trade_repo=trade_repo,
        broker=broker,
        starting_equity_per_strategy=10_000.0,
    )
    runner = BaselineRunner(
        broker=broker,
        book_manager=book_manager,
        book_repo=book_repo,
        trade_repo=trade_repo,
        strategies=[],
        engine_state_repo=store,
        tenant_id="default",
    )
    return runner, broker, book_repo, trade_repo


def _bracket(*, max_hold_seconds: int) -> BracketRequest:
    return BracketRequest(
        symbol="SPY",
        side="BUY",
        qty=10,
        entry_type="market",
        limit_price=None,
        take_profit_price=150.0,
        stop_price=80.0,
        stop_limit_price=None,
        max_hold_seconds=max_hold_seconds,
    )


async def _open_position(db, store: _FakeEngineState):
    """Boot a runner, open a book, and fill a 7-day virtual entry.
    Returns (book_id, trade_id, order_id)."""
    runner, broker, book_repo, trade_repo = _build_runner(db, store)
    book_id = await book_repo.open_book(
        strategy_id="TURN_OF_MONTH", starting_equity=10_000.0,
    )
    broker.register_book(book_id=book_id, strategy_id="TURN_OF_MONTH")
    broker._books[book_id].last_price["SPY"] = 100.0
    ref = await broker.submit_bracket(
        book_id=book_id,
        req=_bracket(max_hold_seconds=7 * 86_400),
        strategy_id="TURN_OF_MONTH",
    )
    trade_id = runner._order_to_trade_id[ref.id]
    return book_id, trade_id, ref.id


@pytest.mark.asyncio
async def test_entry_fill_persists_open_state(db):
    store = _FakeEngineState()
    _book_id, trade_id, order_id = await _open_position(db, store)

    saved = store.data.get("baseline_open_orders")
    assert isinstance(saved, dict), "entry fill must persist open state"
    orders = saved["orders"]
    assert len(orders) == 1
    assert orders[0]["symbol"] == "SPY"
    assert orders[0]["order_id"] == order_id
    # JSON round-trips dict keys as strings; ids must map back.
    assert int(saved["order_to_trade"][order_id]) == trade_id


@pytest.mark.asyncio
async def test_restart_preserves_open_multiday_hold_and_it_stays_closable(db):
    """The headline A5 case: restart mid-hold → the OPEN row survives,
    the virtual order is rebuilt, and the position still closes normally
    (here: TARGET) with real P&L — instead of being orphan-cancelled."""
    store = _FakeEngineState()
    book_id, trade_id, order_id = await _open_position(db, store)

    # ── simulated restart: fresh runner + memory-empty broker ──
    runner2, broker2, _book_repo2, trade_repo2 = _build_runner(db, store)
    await runner2.warmup()

    row = await trade_repo2.get(trade_id)
    assert row is not None
    assert row.status == "OPEN", (
        f"restored multi-day hold must stay OPEN, got {row.status} "
        f"({row.reason})"
    )
    assert broker2.list_open_orders(book_id) == [order_id]
    assert runner2._order_to_trade_id.get(order_id) == trade_id
    assert runner2._order_to_book_id.get(order_id) == book_id

    # The restored position is still MANAGED: a REAL mark through the
    # target closes the very same trade row. (Post-ship audit round 2: a
    # restored order's STOP/TARGET are evaluated only against a real mark
    # — never the restore seed — so the mark arrives via market data.)
    broker2.market_data = SimpleNamespace(
        last_bar=lambda symbol, timeframe="5Min": SimpleNamespace(close=160.0)
    )
    await broker2.tick()

    row = await trade_repo2.get(trade_id)
    assert row.status == "CLOSED"
    assert row.reason == "TARGET"
    assert row.pnl is not None and row.pnl > 0


@pytest.mark.asyncio
async def test_genuine_orphans_are_still_cancelled(db):
    """An OPEN row with NO reconstructable broker state (pre-P.97 legacy
    row, or a lost export) still gets the P.45.Z orphan cancel."""
    store = _FakeEngineState()
    runner, _broker, book_repo, trade_repo = _build_runner(db, store)
    book_id = await book_repo.open_book(
        strategy_id="ORB_BREAKOUT", starting_equity=10_000.0,
    )
    orphan_id = await trade_repo.insert({
        "tenant_id": "default",
        "book_id": book_id,
        "strategy_id": "ORB_BREAKOUT",
        "symbol": "QQQ",
        "side": "BUY",
        "entry_time": datetime.now(UTC).replace(tzinfo=None),
        "entry_price": 400.0,
        "qty": 5,
        "status": "OPEN",
    })

    await runner.warmup()

    row = await trade_repo.get(orphan_id)
    assert row.status == "CANCELED"
    assert row.reason == "ORPHANED_AT_RESTART"


@pytest.mark.asyncio
async def test_restore_and_orphan_cancel_coexist(db):
    """One restorable hold + one genuine orphan in the same warmup: the
    hold survives, the orphan is cancelled — the cancel is targeted."""
    store = _FakeEngineState()
    _book_id, held_trade_id, _order_id = await _open_position(db, store)

    runner2, _broker2, book_repo2, trade_repo2 = _build_runner(db, store)
    orphan_book = await book_repo2.open_book(
        strategy_id="ORB_BREAKOUT", starting_equity=10_000.0,
    )
    orphan_id = await trade_repo2.insert({
        "tenant_id": "default",
        "book_id": orphan_book,
        "strategy_id": "ORB_BREAKOUT",
        "symbol": "QQQ",
        "side": "BUY",
        "entry_time": datetime.now(UTC).replace(tzinfo=None),
        "entry_price": 400.0,
        "qty": 5,
        "status": "OPEN",
    })

    await runner2.warmup()

    held = await trade_repo2.get(held_trade_id)
    orphan = await trade_repo2.get(orphan_id)
    assert held.status == "OPEN"
    assert orphan.status == "CANCELED"


@pytest.mark.asyncio
async def test_restored_overheld_order_closes_time_max_hold(db):
    """An order restored PAST its max-hold horizon is enforced as
    TIME_MAX_HOLD — it neither vanishes nor rides forever. P.97 post-ship
    audit: the close is DEFERRED while the symbol has no real mark yet
    (closing at the stale entry seed fabricated a ~0 P&L), then fires
    once a real mark arrives or the 15-minute warm-up grace expires."""
    store = _FakeEngineState()
    book_id, trade_id, _order_id = await _open_position(db, store)

    # Backdate the persisted submitted_at to 8 days ago (7-day hold).
    saved = store.data["baseline_open_orders"]
    saved["orders"][0]["submitted_at"] = (
        datetime.now(UTC) - timedelta(days=8)
    ).isoformat()

    runner2, broker2, _book_repo2, trade_repo2 = _build_runner(db, store)
    await runner2.warmup()
    assert broker2.list_open_orders(book_id), "order must be restored"

    # No market data on this broker → no real mark → deferred (still OPEN).
    await broker2.tick()
    row = await trade_repo2.get(trade_id)
    assert row.status == "OPEN"

    # Grace expired → the documented close-at-seed fires.
    broker2._started_at = datetime.now(UTC) - timedelta(minutes=16)
    await broker2.tick()
    row = await trade_repo2.get(trade_id)
    assert row.status == "CLOSED"
    assert row.reason == "TIME_MAX_HOLD"


@pytest.mark.asyncio
async def test_restore_skips_orders_whose_trade_row_is_not_open(db):
    """A persisted order mapped to a CLOSED/CANCELED trade row is NOT
    resurrected — DB truth wins over the stale export."""
    store = _FakeEngineState()
    book_id, trade_id, _order_id = await _open_position(db, store)

    # Close the row out-of-band (e.g. the old process closed it after
    # the export was taken... then crashed before re-persisting).
    trade_repo = BaselineTradeRepo(db)
    await trade_repo.mark_closed(
        trade_id,
        exit_time=datetime.now(UTC).replace(tzinfo=None),
        exit_price=101.0,
        pnl=10.0,
        pnl_pct=0.001,
        reason="TARGET",
    )

    runner2, broker2, _book_repo2, trade_repo2 = _build_runner(db, store)
    await runner2.warmup()

    assert broker2.list_open_orders(book_id) == []
    assert runner2._order_to_trade_id == {}
    row = await trade_repo2.get(trade_id)
    assert row.status == "CLOSED"  # untouched


@pytest.mark.asyncio
async def test_exit_fill_removes_order_from_persisted_state(db):
    """After a close, the persisted export no longer carries the order —
    a later restart cannot resurrect an already-closed position."""
    store = _FakeEngineState()
    book_id, _trade_id, order_id = await _open_position(db, store)
    runner, broker, _book_repo, _trade_repo = _build_runner(db, store)
    await runner.warmup()  # restore into this runner so IT owns the close

    # Post-ship audit round 2: a restored order exits only on a REAL mark.


    broker.market_data = SimpleNamespace(


        last_bar=lambda symbol, timeframe="5Min": SimpleNamespace(close=160.0)


    )
    await broker.tick()

    saved = store.data["baseline_open_orders"]
    assert saved["orders"] == []
    assert order_id not in saved["order_to_trade"]


@pytest.mark.asyncio
async def test_restore_failure_does_not_blanket_cancel(db, monkeypatch):
    """Review [23] — a TRANSIENT restore error (valid export present but
    the open_trade_ids query blips) must NOT fall through to the blanket
    orphan-cancel that destroys reconstructable holds."""
    store = _FakeEngineState()
    book_id, trade_id, _order_id = await _open_position(db, store)

    runner2, _broker2, _book_repo2, trade_repo2 = _build_runner(db, store)

    # Make the open_trade_ids read raise (transient) during THIS warmup.
    async def _boom(*a, **k):
        raise RuntimeError("transient db error")

    monkeypatch.setattr(runner2.trade_repo, "open_trade_ids", _boom)
    await runner2.warmup()

    # The OPEN row must SURVIVE — not be blanket-cancelled.
    row = await trade_repo2.get(trade_id)
    assert row.status == "OPEN", (
        f"a transient restore error blanket-cancelled a reconstructable "
        f"hold (status={row.status})"
    )


@pytest.mark.asyncio
async def test_on_books_reset_clears_broker_and_persisted_state(db):
    """Review [22] — after a reset the broker's live orders + the maps +
    the persisted snapshot are cleared, so a later exit fill can't
    resurrect a canceled row and a restart can't restore it."""
    store = _FakeEngineState()
    book_id, trade_id, order_id = await _open_position(db, store)
    runner, broker, _book_repo, trade_repo = _build_runner(db, store)
    await runner.warmup()  # this runner owns the restored order + maps
    assert broker.list_open_orders(book_id)  # live
    assert runner._order_to_trade_id  # mapped

    await runner.on_books_reset()

    assert broker.list_open_orders(book_id) == []
    assert runner._order_to_trade_id == {}
    assert runner._order_to_book_id == {}
    assert store.data["baseline_open_orders"]["orders"] == []

    # A restart now restores NOTHING (the snapshot is empty).
    runner2, broker2, _b2, _t2 = _build_runner(db, store)
    await runner2.warmup()
    assert broker2.list_open_orders(book_id) == []


@pytest.mark.asyncio
async def test_open_symbols_reports_live_book_positions(db):
    """Review [18]/[34] — the broker exposes a book's open symbols so the
    baseline ctx's open_positions is live (was {} → strategies re-entered
    every day and STACKED positions)."""
    store = _FakeEngineState()
    book_id, _tid, _oid = await _open_position(db, store)
    runner, broker, _br, _tr = _build_runner(db, store)
    await runner.warmup()
    assert broker.open_symbols(book_id) == {"SPY"}
    # An unknown book → empty set, never a crash.
    assert broker.open_symbols(999) == set()
