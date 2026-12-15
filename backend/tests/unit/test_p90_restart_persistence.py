"""P.90 Batch 3 — restart persistence + zombie states.

B1 — kill/pause/strategy-toggle state survives a restart: the 2h
    keep-alive relaunch used to silently resume a killed or paused bot
    and re-arm deliberately-disabled strategies.
B3 — the executor's order→trade map is rehydrated from the book + one
    nested list_orders call, so pre-restart stop/target fills close in
    real time instead of falling to the reconciler's estimated mark.
B5 — zombie states: a CANCELED row whose resting entry later filled is
    re-adopted (Direction-3 widened); our own stamped fill with no book
    row is adopted as an OPEN, managed trade with a default horizon.
C7 — persisted loop watermarks (`_watermark_delay`): overdue loops fire
    after a short settle instead of re-waiting 6h/24h boot delays.
C8 — a duplicate launch exits on the port guard WITHOUT running the
    DB bootstrap (no second-process alembic against the live DB).
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.db.repos.slippage_repo import SlippageRepo
from app.db.repos.trades_repo import TradesRepo
from app.lifespan import _watermark_delay
from app.modules.executor.kill_switch import KillSwitch
from app.modules.executor.paper import PaperExecutor
from app.modules.executor.reconciler import Reconciler
from app.modules.market_data.alpaca_client import _instance_tag
from app.modules.risk.sizing import OrderPlan


# ───────────────────────── B1 — kill-state restore ───────────────────────────


@pytest.mark.asyncio
async def test_restore_killed_state_blocks_reengage_and_reads_killed():
    ks = KillSwitch(alpaca=SimpleNamespace())
    assert ks.killed is False
    ks.restore_killed_state(True)
    assert ks.killed is True
    # A restored kill behaves like an engaged one: re-engage is a no-op
    # (no broker calls on an already-flat book).
    out = await ks.engage(reason="TEST")
    # `own_rows` (P.91 Batch 5) reports how many of OUR open rows the kill
    # had to flatten — 0 on the already-engaged short-circuit.
    # P.91 Batch 7 — a re-press now carries `already_engaged` so the
    # endpoint cannot upgrade its zeros into a clean "complete" verdict.
    assert out["already_engaged"] is True
    assert out == {
        "already_engaged": True,
        "orders_canceled": 0,
        "positions_closed": 0,
        "retries": 0,
        "own_rows": 0,
    }


@pytest.mark.asyncio
async def test_restore_killed_state_false_is_inert():
    ks = KillSwitch(alpaca=SimpleNamespace())
    ks.restore_killed_state(False)
    assert ks.killed is False


# ───────────────────────── C7 — watermark delay math ─────────────────────────


def test_watermark_first_boot_keeps_designed_delay():
    assert _watermark_delay(
        None, interval_s=24 * 3600, first_boot_delay_s=6 * 3600
    ) == pytest.approx(6 * 3600)


def test_watermark_overdue_loop_fires_after_short_settle():
    """A 24h-interval loop last run 3 days ago must NOT wait the 6h boot
    delay again (the restart-heavy failure mode) — 120s settle only."""
    last = (datetime.now(UTC) - timedelta(days=3)).isoformat()
    assert _watermark_delay(
        last, interval_s=24 * 3600, first_boot_delay_s=6 * 3600
    ) == pytest.approx(120.0)


def test_watermark_not_yet_due_sleeps_the_remainder():
    now = datetime(2026, 8, 13, 12, 0, tzinfo=UTC)
    last = (now - timedelta(hours=20)).isoformat()
    d = _watermark_delay(
        last, interval_s=24 * 3600, first_boot_delay_s=6 * 3600, now=now
    )
    assert d == pytest.approx(4 * 3600)


def test_watermark_garbage_falls_back_to_boot_delay():
    assert _watermark_delay(
        "not-a-date", interval_s=3600, first_boot_delay_s=99.0
    ) == pytest.approx(99.0)


# ───────────────────────── B3 — order-index rehydration ──────────────────────


class _RehydrateAlpaca:
    """Serves the OPEN row's parent order with nested bracket legs."""

    def __init__(self, parent_id):
        self._parent_id = parent_id

    async def submit_bracket(self, req):
        return SimpleNamespace(id=self._parent_id, legs=[])

    async def get_account(self):
        return SimpleNamespace(equity=10_000_000.0)

    async def list_orders(self, *, status="all", limit=200):
        return [SimpleNamespace(
            id=self._parent_id, symbol="AAPL", side="BUY", qty=10,
            status="filled", filled_avg_price=100.0,
            filled_at=datetime.now(UTC), submitted_at=datetime.now(UTC),
            legs=[
                SimpleNamespace(id="leg-tp-1", order_type="limit"),
                SimpleNamespace(id="leg-sl-1", order_type="stop"),
            ],
        )]


def _plan(qty=10):
    return OrderPlan(
        symbol="AAPL", side="BUY", qty=qty, entry_price=100.0,
        stop_price=98.0, target_price=104.0, stop_limit_price=97.9,
        max_hold_seconds=3600, price_tier="MID", atr_stop_mult=1.5,
        atr_target_mult=3.0, hold_mult=1.0, binding_cap="risk",
    )


@pytest.mark.asyncio
async def test_rehydrate_relinks_parent_and_child_leg_ids(db):
    trades = TradesRepo(db)
    # Instance 1 submits (index populated), then "restarts" — a FRESH
    # executor object has an empty index.
    ex1 = PaperExecutor(
        alpaca=_RehydrateAlpaca("ord-rh"), trades=trades,
        slippage=SlippageRepo(db), mode="PAPER",
    )
    res = await ex1.submit(_plan(), signal_score=0.7, signal_tags=[])
    assert res is not None
    ex2 = PaperExecutor(
        alpaca=_RehydrateAlpaca("ord-rh"), trades=trades,
        slippage=SlippageRepo(db), mode="PAPER",
    )
    assert ex2._order_index == {}
    n = await ex2.rehydrate_order_index()
    assert n == 1
    tid = res.trade_id
    assert ex2._order_index["ord-rh"] == tid
    assert ex2._order_index["leg-tp-1"] == tid
    assert ex2._order_index["leg-sl-1"] == tid
    assert ex2._trade_order_ids[tid] == {"ord-rh", "leg-tp-1", "leg-sl-1"}
    assert {"leg-tp-1", "leg-sl-1"} <= ex2._leg_ids


@pytest.mark.asyncio
async def test_rehydrate_survives_broker_read_failure(db):
    """A failed list_orders still indexes the PARENT ids from the book."""
    trades = TradesRepo(db)
    ex1 = PaperExecutor(
        alpaca=_RehydrateAlpaca("ord-rh2"), trades=trades,
        slippage=SlippageRepo(db), mode="PAPER",
    )
    res = await ex1.submit(_plan(), signal_score=0.7, signal_tags=[])
    assert res is not None

    class _Broken(_RehydrateAlpaca):
        async def list_orders(self, *, status="all", limit=200):
            raise RuntimeError("broker down")

    ex2 = PaperExecutor(
        alpaca=_Broken("ord-rh2"), trades=trades,
        slippage=SlippageRepo(db), mode="PAPER",
    )
    n = await ex2.rehydrate_order_index()
    assert n == 1
    assert ex2._order_index["ord-rh2"] == res.trade_id


@pytest.mark.asyncio
async def test_rehydrate_empty_book_is_noop(db):
    ex = PaperExecutor(
        alpaca=_RehydrateAlpaca("x"), trades=TradesRepo(db),
        slippage=SlippageRepo(db), mode="PAPER",
    )
    assert await ex.rehydrate_order_index() == 0
    assert ex._order_index == {}


# ───────────────────────── B5 — zombie-state recovery ────────────────────────


_FILLED_AT = datetime(2026, 8, 13, 14, 0, tzinfo=UTC)


class _SubmitAlpaca:
    def __init__(self, order_id):
        self._id = order_id

    async def submit_bracket(self, req):
        return SimpleNamespace(id=self._id, legs=[])

    async def get_account(self):
        return SimpleNamespace(equity=10_000_000.0)


class _RecAlpaca:
    def __init__(self, *, orders=(), positions=()):
        self.orders = list(orders)
        self.positions = list(positions)

    async def list_orders(self, *, status="all", limit=200):
        return list(self.orders)

    async def list_positions(self):
        return list(self.positions)

    async def get_quote(self, symbol):
        return None


@pytest.mark.asyncio
async def test_canceled_row_with_later_filled_entry_is_readopted(db):
    """B5 — the delayed-limit-fill zombie: the book marked the row
    CANCELED, but the resting entry LATER filled at the broker. The
    widened Direction-3 re-adopts it as OPEN with the broker's real
    entry price."""
    trades = TradesRepo(db)
    ex = PaperExecutor(
        alpaca=_SubmitAlpaca("ord-z1"), trades=trades,
        slippage=SlippageRepo(db), mode="PAPER",
    )
    res = await ex.submit(_plan(qty=10), signal_score=0.7, signal_tags=[])
    assert res is not None
    await trades.update_fields(
        res.trade_id, status="CANCELED", reason="NEVER_FILLED",
        sm_state="CANCELED",
    )
    own_order = SimpleNamespace(
        id="ord-z1", symbol="AAPL", side="BUY", qty=10, status="filled",
        order_type="market", filled_avg_price=99.7, filled_at=_FILLED_AT,
        submitted_at=_FILLED_AT, client_order_id="", legs=[],
    )
    alpaca = _RecAlpaca(
        orders=[own_order],
        positions=[SimpleNamespace(symbol="AAPL", qty=10)],
    )
    out = await Reconciler(alpaca=alpaca, trades=trades).run_once()
    assert out["readopted"] == 1
    t = await trades.get(res.trade_id)
    assert t.status == "OPEN"
    assert t.sm_state == "ENTERED"
    assert t.entry_price == pytest.approx(99.7)  # broker fill, not intended
    assert "orphan_readopted" in (t.signal_tags or [])


@pytest.mark.asyncio
async def test_own_stamped_fill_with_no_row_adopts_as_open(db):
    """B5 — a crash between broker submit and DB insert: OUR stamped
    entry fill with a matching live position becomes an OPEN, MANAGED
    row with a default horizon — not an inert RECONCILED row."""
    trades = TradesRepo(db)
    coid = f"tra-{_instance_tag()}-abcdef123456"
    own_order = SimpleNamespace(
        id="ord-z2", symbol="MSFT", side="BUY", qty=5, status="filled",
        order_type="market", filled_avg_price=410.0, filled_at=_FILLED_AT,
        submitted_at=_FILLED_AT, client_order_id=coid, legs=[],
    )
    alpaca = _RecAlpaca(
        orders=[own_order],
        positions=[SimpleNamespace(symbol="MSFT", qty=5)],
    )
    out = await Reconciler(alpaca=alpaca, trades=trades).run_once()
    assert out["inserted"] == 1
    row = await trades.get_by_alpaca_order_id("ord-z2")
    assert row is not None
    assert row.status == "OPEN"
    assert row.sm_state == "ENTERED"
    assert int(row.max_hold_seconds or 0) == 4 * 3600
    assert "orphan_ingested_open" in (row.signal_tags or [])


@pytest.mark.asyncio
async def test_foreign_stamped_fill_still_ingests_as_reconciled(db):
    """Another install's stamped fill keeps the inert RECONCILED ingest
    (external-activity surfacing) — never an OPEN managed row."""
    trades = TradesRepo(db)
    own_order = SimpleNamespace(
        id="ord-z3", symbol="SPY", side="BUY", qty=100, status="filled",
        order_type="market", filled_avg_price=640.0, filled_at=_FILLED_AT,
        submitted_at=_FILLED_AT,
        client_order_id="tra-ffffffff-deadbeef0000", legs=[],
    )
    alpaca = _RecAlpaca(
        orders=[own_order],
        positions=[SimpleNamespace(symbol="SPY", qty=100)],
    )
    out = await Reconciler(alpaca=alpaca, trades=trades).run_once()
    assert out["inserted"] == 1
    row = await trades.get_by_alpaca_order_id("ord-z3")
    assert row is not None
    assert row.status == "RECONCILED"


@pytest.mark.asyncio
async def test_own_stamped_fill_with_later_close_not_adopted_open(db):
    """A later filled opposite-side order means the position may not be
    this fill's anymore — falls back to the inert RECONCILED ingest."""
    trades = TradesRepo(db)
    coid = f"tra-{_instance_tag()}-abcdef654321"
    entry = SimpleNamespace(
        id="ord-z4", symbol="NVDA", side="BUY", qty=5, status="filled",
        order_type="market", filled_avg_price=180.0, filled_at=_FILLED_AT,
        submitted_at=_FILLED_AT, client_order_id=coid, legs=[],
    )
    later_sell = SimpleNamespace(
        id="ord-z5", symbol="NVDA", side="SELL", qty=5, status="filled",
        order_type="market", filled_avg_price=181.0,
        filled_at=_FILLED_AT + timedelta(minutes=30),
        submitted_at=_FILLED_AT, client_order_id="", legs=[],
    )
    alpaca = _RecAlpaca(
        orders=[entry, later_sell],
        positions=[SimpleNamespace(symbol="NVDA", qty=5)],
    )
    await Reconciler(alpaca=alpaca, trades=trades).run_once()
    row = await trades.get_by_alpaca_order_id("ord-z4")
    assert row is not None
    assert row.status == "RECONCILED"  # conservative — never OPEN


# ───────────────────────── B4 — close fan-out callback ───────────────────────


@pytest.mark.asyncio
async def test_paper_close_invokes_on_close_callback(db):
    trades = TradesRepo(db)

    class _CloseAlpaca(_SubmitAlpaca):
        async def close_position(self, symbol, qty=None):
            return SimpleNamespace(id="close-1", filled_avg_price=101.0)

        async def cancel_order(self, order_id):
            return None

        async def get_quote(self, symbol):
            return None

    ex = PaperExecutor(
        alpaca=_CloseAlpaca("ord-cb"), trades=trades,
        slippage=SlippageRepo(db), mode="PAPER",
    )
    seen = []

    async def _cb(row):
        seen.append(row)

    ex.on_close = _cb
    res = await ex.submit(_plan(qty=10), signal_score=0.7, signal_tags=[])
    assert res is not None
    await trades.update_fields(res.trade_id, sm_state="ENTERED")
    ok = await ex.close(res.trade_id, reason="MAX_HOLD")
    assert ok is True
    assert len(seen) == 1
    assert seen[0].id == res.trade_id
    assert seen[0].status == "CLOSED"


@pytest.mark.asyncio
async def test_on_close_callback_error_never_breaks_the_close(db):
    trades = TradesRepo(db)

    class _CloseAlpaca(_SubmitAlpaca):
        async def close_position(self, symbol, qty=None):
            return SimpleNamespace(id="close-2", filled_avg_price=101.0)

        async def cancel_order(self, order_id):
            return None

        async def get_quote(self, symbol):
            return None

    ex = PaperExecutor(
        alpaca=_CloseAlpaca("ord-cb2"), trades=trades,
        slippage=SlippageRepo(db), mode="PAPER",
    )

    async def _boom(row):
        raise RuntimeError("callback bug")

    ex.on_close = _boom
    res = await ex.submit(_plan(qty=10), signal_score=0.7, signal_tags=[])
    assert res is not None
    await trades.update_fields(res.trade_id, sm_state="ENTERED")
    assert await ex.close(res.trade_id, reason="MAX_HOLD") is True
    t = await trades.get(res.trade_id)
    assert t.status == "CLOSED"
