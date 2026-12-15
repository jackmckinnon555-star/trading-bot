"""P.102 — the trade-updates stream is live; its fills and the Reconciler's
REST sync now observe the SAME exits, so every close must be booked once.

Before P.102 the stream never connected, so `PaperExecutor.handle_fill` never
ran in production and these interleavings could not happen. Each test forces
one interleaving at the exact await boundary where it occurs, and fails on the
pre-P.102 code:

  * the Reconciler re-OPENED (pnl wiped) a row the stream closed between its
    positions read and its `list_open()` snapshot (Direction 3);
  * the Reconciler re-closed, re-audited and re-notified a row the stream
    closed after its snapshot (Direction 2 (c));
  * handle_fill / close() re-closed and re-notified a row another path closed
    between their status check and their write;
  * a multi-execution entry booked its LAST execution price, not the blend.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.db.repos.slippage_repo import SlippageRepo
from app.db.repos.trades_repo import TradesRepo, close_trade_if_open
from app.modules.executor.paper import PaperExecutor
from app.modules.executor.reconciler import Reconciler
from app.modules.market_data.models import Fill
from app.modules.risk.sizing import OrderPlan


def _plan(symbol="AAPL", side="BUY", qty=10):
    return OrderPlan(
        symbol=symbol, side=side, qty=qty, entry_price=100.0,
        stop_price=98.0, target_price=104.0, stop_limit_price=97.9,
        max_hold_seconds=3600, price_tier="MID", atr_stop_mult=1.5,
        atr_target_mult=3.0, hold_mult=1.0, binding_cap="risk",
    )


class _Broker:
    """Bracket submit + the reads the Reconciler makes. `on_positions_read`
    runs right after the positions snapshot is taken (the Direction-3 race
    window opens there)."""

    def __init__(self):
        self.orders: list = []
        self.positions: list = []
        self.on_positions_read = None
        self.close_order = SimpleNamespace(id="close-1", filled_avg_price=101.5)

    async def submit_bracket(self, req):
        return SimpleNamespace(
            id="ord-1",
            legs=[SimpleNamespace(id="leg-tp", order_type="limit"),
                  SimpleNamespace(id="leg-sl", order_type="stop")],
        )

    async def get_account(self):
        return SimpleNamespace(equity=10_000_000.0)

    async def list_orders(self, *, status="all", limit=200, **_kw):
        return list(self.orders)

    async def list_positions(self):
        snapshot = list(self.positions)
        if self.on_positions_read is not None:
            cb, self.on_positions_read = self.on_positions_read, None
            await cb()
        return snapshot

    async def close_position(self, symbol, qty=None):
        return self.close_order

    async def cancel_order(self, order_id):
        pass

    async def get_quote(self, symbol):
        return None


class _Recorder:
    def __init__(self):
        self.calls: list = []

    async def __call__(self, *args, **kwargs):
        self.calls.append(args)


class _Audit:
    def __init__(self):
        self.actions: list[str] = []

    async def record(self, *, action, user="system", payload=None):
        self.actions.append(action)


def _entry_order(*, legs, filled_at):
    return SimpleNamespace(
        id="ord-1", symbol="AAPL", side="buy", qty=10, status="filled",
        order_type="market", filled_avg_price=100.0, filled_qty=10,
        filled_at=filled_at, submitted_at=filled_at, legs=legs,
        client_order_id="tra-abcd1234-e1",
    )


def _stop_leg(status):
    filled = status == "filled"
    return SimpleNamespace(
        id="leg-sl", symbol="AAPL", side="sell", qty=10, status=status,
        order_type="stop", filled_avg_price=97.5 if filled else None,
        filled_qty=10 if filled else 0,
        filled_at=datetime.now(UTC) if filled else None,
    )


def _stop_fill():
    return Fill(
        order_id="leg-sl", client_order_id="", symbol="AAPL", side="SELL",
        qty=10, price=97.5, ts=datetime.now(UTC), order_filled_qty=10,
    )


async def _entered_trade(db, broker, trades_cls=TradesRepo):
    trades = trades_cls(db)
    ex = PaperExecutor(
        alpaca=broker, trades=trades, slippage=SlippageRepo(db), mode="PAPER",
    )
    res = await ex.submit(_plan(), signal_score=0.7, signal_tags=["t"])
    assert res is not None
    entry_at = datetime.now(UTC) - timedelta(minutes=5)
    await trades.update_fields(
        res.trade_id,
        sm_state="ENTERED",
        entry_price=100.0,
        entry_time=entry_at.replace(tzinfo=None),
    )
    return ex, trades, res.trade_id, entry_at


# ───────────────────────── repo primitive ─────────────────────────


@pytest.mark.asyncio
async def test_close_if_open_lets_exactly_one_writer_book_the_close(db):
    _, trades, tid, _ = await _entered_trade(db, _Broker())

    first = await trades.close_if_open(tid, status="CLOSED", exit_price=97.5, pnl=-25.0)
    second = await trades.close_if_open(tid, status="CLOSED", exit_price=101.0, pnl=10.0)

    assert (first, second) == (True, False)
    row = await trades.get(tid)
    assert row.exit_price == pytest.approx(97.5)
    assert row.pnl == pytest.approx(-25.0)


@pytest.mark.asyncio
async def test_close_trade_if_open_falls_back_for_repo_doubles_without_it():
    written = []

    class _Old:
        async def update_fields(self, trade_id, **fields):
            written.append((trade_id, fields))

    assert await close_trade_if_open(_Old(), 7, status="CLOSED") is True
    assert written == [(7, {"status": "CLOSED"})]


# ───────────────────────── Reconciler vs stream ─────────────────────────


@pytest.mark.asyncio
async def test_reconciler_does_not_readopt_a_row_the_stream_closed_mid_pass(db):
    """Stop leg fills after the Reconciler read positions; the stream's
    handle_fill closes the row before `list_open()`. The stale position
    snapshot must not re-OPEN that row."""
    broker = _Broker()
    ex, trades, tid, entry_at = await _entered_trade(db, broker)
    broker.orders = [_entry_order(legs=[_stop_leg("new")], filled_at=entry_at)]
    broker.positions = [SimpleNamespace(symbol="AAPL", qty=10)]
    broker.on_positions_read = lambda: ex.handle_fill(_stop_fill(), signal_price=None)
    audit = _Audit()

    out = await Reconciler(alpaca=broker, trades=trades, audit_logger=audit).run_once()

    row = await trades.get(tid)
    assert row.status == "CLOSED", "stream-closed row was re-opened by Direction 3"
    assert row.pnl == pytest.approx((97.5 - 100.0) * 10)
    assert out.get("readopted", 0) == 0
    assert "RECONCILED_ORPHAN_READOPTED" not in audit.actions


@pytest.mark.asyncio
async def test_reconciler_skips_exit_close_the_stream_already_booked(db):
    """The Reconciler's snapshot holds the row OPEN with a filled stop leg;
    the stream closes it before (c) writes. (c) must not re-close, re-audit
    or re-notify."""
    broker = _Broker()
    holder: dict = {}

    class _RacingTrades(TradesRepo):
        async def list_open(self, *a, **kw):
            rows = await super().list_open(*a, **kw)
            cb = holder.pop("after_list_open", None)
            if cb is not None:
                await cb()
            return rows

    ex, trades, tid, entry_at = await _entered_trade(db, broker, _RacingTrades)
    broker.orders = [_entry_order(legs=[_stop_leg("filled")], filled_at=entry_at)]
    broker.positions = []
    ex_closes, rec_closes = _Recorder(), _Recorder()
    ex.on_close = ex_closes
    holder["after_list_open"] = lambda: ex.handle_fill(_stop_fill(), signal_price=None)
    audit = _Audit()
    rec = Reconciler(alpaca=broker, trades=trades, audit_logger=audit)
    rec.on_close = rec_closes

    out = await rec.run_once()

    assert (await trades.get(tid)).status == "CLOSED"
    assert len(ex_closes.calls) == 1
    assert rec_closes.calls == []
    assert "RECONCILED_TRADE_CLOSED" not in audit.actions
    assert (out["exits_closed"], out["external_closed"]) == (0, 0)


# ───────────────────────── executor paths ─────────────────────────


@pytest.mark.asyncio
async def test_handle_fill_exit_does_not_rebook_a_row_closed_after_its_check(db):
    broker = _Broker()
    holder: dict = {}

    class _RacingTrades(TradesRepo):
        async def get(self, trade_id):
            row = await super().get(trade_id)
            cb = holder.pop("after_get", None)
            if cb is not None:
                await cb()
            return row

    ex, trades, tid, _ = await _entered_trade(db, broker, _RacingTrades)
    closes = _Recorder()
    ex.on_close = closes

    async def _reconciler_closes_it():
        await trades.update_fields(
            tid, status="CLOSED", sm_state="CLOSED", exit_price=97.4,
            pnl=-26.0, reason="STOP",
        )

    holder["after_get"] = _reconciler_closes_it
    await ex.handle_fill(_stop_fill(), signal_price=None)

    row = await trades.get(tid)
    assert row.exit_price == pytest.approx(97.4)  # the first close stands
    assert closes.calls == []


@pytest.mark.asyncio
async def test_close_does_not_rebook_a_row_a_stream_fill_closed_meanwhile(db):
    broker = _Broker()
    holder = {"gets": 0}

    class _RacingTrades(TradesRepo):
        async def get(self, trade_id):
            row = await super().get(trade_id)
            holder["gets"] += 1
            # close() re-reads the row after the broker call (P.50.E1); the
            # stop leg's stream fill lands right after that re-read.
            if holder["gets"] == 2:
                await ex.handle_fill(_stop_fill(), signal_price=None)
            return row

    ex, trades, tid, _ = await _entered_trade(db, broker, _RacingTrades)
    closes = _Recorder()
    ex.on_close = closes

    ok = await ex.close(tid, reason="MAX_HOLD")

    assert ok is True
    row = await trades.get(tid)
    assert row.exit_price == pytest.approx(97.5)  # the stream's close stands
    assert len(closes.calls) == 1  # handle_fill's, not a second from close()


# ───────────────────────── blended entry price ─────────────────────────


@pytest.mark.asyncio
async def test_multi_execution_entry_books_the_blended_average(db):
    broker = _Broker()
    trades = TradesRepo(db)
    ex = PaperExecutor(
        alpaca=broker, trades=trades, slippage=SlippageRepo(db), mode="PAPER",
    )
    res = await ex.submit(_plan(), signal_score=0.7, signal_tags=["t"])
    now = datetime.now(UTC)
    await ex.handle_fill(
        Fill(order_id="ord-1", client_order_id="", symbol="AAPL", side="BUY",
             qty=4, price=100.0, ts=now, order_filled_qty=4,
             order_filled_avg_price=100.0),
        signal_price=None,
    )
    await ex.handle_fill(
        Fill(order_id="ord-1", client_order_id="", symbol="AAPL", side="BUY",
             qty=6, price=101.0, ts=now, order_filled_qty=10,
             order_filled_avg_price=100.6),
        signal_price=None,
    )
    row = await trades.get(res.trade_id)
    assert row.entry_price == pytest.approx(100.6)
    assert row.qty == 10


@pytest.mark.asyncio
async def test_trade_update_decodes_the_orders_blended_average():
    """Through alpaca-py's real TradeUpdate model."""
    from alpaca.trading import TradeUpdate

    from app.modules.market_data.alpaca_client import AlpacaClient

    order = {
        "id": "61e69015-8549-4bfd-b9c3-01e75843f47d",
        "client_order_id": "tra-abcd1234-e0123456789a",
        "created_at": "2026-09-14T14:30:00Z", "updated_at": "2026-09-14T14:30:01Z",
        "submitted_at": "2026-09-14T14:30:00Z", "filled_at": "2026-09-14T14:30:01Z",
        "expired_at": None, "canceled_at": None, "failed_at": None,
        "replaced_at": None, "replaced_by": None, "replaces": None,
        "asset_id": "b0b6dd9d-8b9b-48a9-ba46-b9d54906e415", "symbol": "AAPL",
        "asset_class": "us_equity", "notional": None, "qty": "10",
        "filled_qty": "10", "filled_avg_price": "100.6", "order_class": "bracket",
        "order_type": "market", "type": "market", "side": "buy",
        "time_in_force": "day", "limit_price": None, "stop_price": None,
        "status": "filled", "extended_hours": False, "legs": None,
        "trail_percent": None, "trail_price": None, "hwm": None,
    }
    tu = TradeUpdate(
        event="fill", timestamp="2026-09-14T14:30:01Z", order=order,
        position_qty="10", price="101.0", qty="6",
        execution_id="7e1a2b3c-0000-4000-8000-000000000001",
    )
    c = AlpacaClient.__new__(AlpacaClient)
    got: list[Fill] = []

    async def _h(f):
        got.append(f)

    c._fill_handlers = [_h]
    await c._on_trade_update(tu)

    assert len(got) == 1
    f = got[0]
    assert (f.side, f.qty, f.price, f.order_filled_qty) == ("BUY", 6, 101.0, 10)
    assert f.order_filled_avg_price == pytest.approx(100.6)
