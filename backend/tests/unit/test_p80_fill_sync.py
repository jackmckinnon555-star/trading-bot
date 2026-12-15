"""P.80.B/C — broker-truth fill sync in the Reconciler.

The trade-updates stream cannot be trusted on the shared paper account
(one consumer per account; another install may hold it), so the reconciler
recovers fills from the ORDER RECORD:

  * a filled entry finalizes the PENDING_FILL row (real entry price,
    sm_state=ENTERED),
  * a filled bracket child leg closes the trade with the REAL exit fill
    (pnl + TARGET/STOP),
  * NEVER_FILLED requires broker evidence (terminal status + zero fill) —
    the old sm_state-only stamp that ERASED five genuinely-filled
    round-trips (July 15-17 2026, net +$525.27) is pinned dead here,
  * every book mutation emits an audit row (LIVE DECISIONS visibility).

Fakes mirror `AlpacaClient._map_order` output (normalized status strings,
`order_type`, nested `legs`).
"""
from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.db.repos.slippage_repo import SlippageRepo
from app.db.repos.trades_repo import TradesRepo
from app.modules.executor.paper import PaperExecutor
from app.modules.executor.reconciler import Reconciler
from app.modules.risk.sizing import OrderPlan

_FILLED_AT = datetime(2026, 7, 17, 13, 45, tzinfo=UTC)
_LEG_FILLED_AT = datetime(2026, 7, 17, 13, 51, tzinfo=UTC)


def _leg(oid, *, order_type, status="filled", price=None, side="SELL",
         symbol="AAPL", qty=223, filled_at=_LEG_FILLED_AT):
    return SimpleNamespace(
        id=oid,
        symbol=symbol,
        side=side,
        qty=qty,
        status=status,
        order_type=order_type,
        filled_avg_price=price,
        filled_at=filled_at if price is not None else None,
        submitted_at=_FILLED_AT,
        legs=[],
    )


def _parent(oid, *, symbol="AAPL", side="BUY", qty=223, status="filled",
            price=333.91, filled_at=_FILLED_AT, legs=()):
    return SimpleNamespace(
        id=oid,
        symbol=symbol,
        side=side,
        qty=qty,
        status=status,
        order_type="market",
        filled_avg_price=price,
        filled_at=filled_at,
        submitted_at=_FILLED_AT,
        legs=list(legs),
    )


class _Alpaca:
    def __init__(self, *, orders=(), positions=()):
        self.orders = list(orders)
        self.positions = list(positions)

    async def list_orders(self, *, status="all", limit=200):
        return list(self.orders)

    async def list_positions(self):
        return list(self.positions)

    async def get_quote(self, symbol):
        return None


class _SubmitAlpaca:
    def __init__(self, order_id):
        self._id = order_id

    async def submit_bracket(self, req):
        return SimpleNamespace(id=self._id, legs=[])

    # P.90 A3 — PAPER submits now pass through the paper-ceilings gate,
    # which fail-safes (blocks) on a broken account read; the fake must
    # serve an equity large enough that the fixtures' positions clear
    # the 10%-per-position ceiling.
    async def get_account(self):
        return SimpleNamespace(equity=1_000_000.0)


class _AuditRecorder:
    def __init__(self):
        self.rows: list[tuple[str, dict]] = []

    async def record(self, *, action, user="system", payload=None):
        self.rows.append((action, payload or {}))

    def actions(self):
        return [a for a, _ in self.rows]


def _plan(symbol="AAPL", side="BUY", qty=223):
    if side == "BUY":
        stop, target, stop_limit = 331.0, 338.0, 330.9
    else:
        stop, target, stop_limit = 338.0, 328.0, 338.1
    return OrderPlan(
        symbol=symbol, side=side, qty=qty, entry_price=333.23,
        stop_price=stop, target_price=target, stop_limit_price=stop_limit,
        max_hold_seconds=3600, price_tier="MID", atr_stop_mult=1.5,
        atr_target_mult=3.0, hold_mult=1.0, binding_cap="risk",
    )


async def _open_pending_trade(db, *, order_id="ord-123", symbol="AAPL",
                              side="BUY", qty=223):
    """A trade exactly as PaperExecutor.submit leaves it when the fill
    stream is dead: OPEN + sm_state PENDING_FILL, entry_price = intended."""
    trades = TradesRepo(db)
    ex = PaperExecutor(
        alpaca=_SubmitAlpaca(order_id), trades=trades,
        slippage=SlippageRepo(db), mode="PAPER",
    )
    res = await ex.submit(
        _plan(symbol, side, qty), signal_score=0.7, signal_tags=["t"]
    )
    assert res is not None
    return trades, res.trade_id


# ───────────── the July-17 regression pin: filled ≠ never-filled ─────────────


@pytest.mark.asyncio
async def test_filled_round_trip_is_closed_with_real_pnl_not_erased(db):
    """THE P.80 pin — the exact July-17 AAPL wipe. Entry filled 223 @
    333.91, stop leg filled @ 331.77, position flat, row still
    PENDING_FILL. The old code stamped CANCELED/NEVER_FILLED (pnl erased);
    the new code books the REAL −$477.22 loss."""
    trades, tid = await _open_pending_trade(db)
    stop_leg = _leg("leg-stop", order_type="stop_limit", price=331.77)
    tp_leg = _leg("leg-tp", order_type="limit", status="canceled")
    audit = _AuditRecorder()
    alpaca = _Alpaca(orders=[_parent("ord-123", legs=[tp_leg, stop_leg])])

    out = await Reconciler(
        alpaca=alpaca, trades=trades, audit_logger=audit
    ).run_once()

    assert out["entry_fills"] == 1
    assert out["exits_closed"] == 1
    assert out["canceled"] == 0
    t = await trades.get(tid)
    assert t.status == "CLOSED"
    assert t.sm_state == "CLOSED"
    assert t.reason == "STOP"
    assert t.entry_price == pytest.approx(333.91)  # real fill, not intended
    assert t.exit_price == pytest.approx(331.77)
    assert t.pnl == pytest.approx(round((331.77 - 333.91) * 223, 2))
    # exit_time from the leg's fill, naive-UTC.
    assert t.exit_time == _LEG_FILLED_AT.replace(tzinfo=None)
    acts = audit.actions()
    assert "RECONCILED_ENTRY_FILL" in acts
    assert "RECONCILED_TRADE_CLOSED" in acts
    assert "TRADE_MARKED_NEVER_FILLED" not in acts


@pytest.mark.asyncio
async def test_target_leg_closes_as_win(db):
    """The July-16 AAPL case: target limit leg filled above entry → TARGET
    win with the real fill prices (this +$620.80 was previously erased)."""
    trades, tid = await _open_pending_trade(db, order_id="ord-121", qty=196)
    tp_leg = _leg("leg-tp", order_type="limit", price=333.617347, qty=196)
    stop_leg = _leg("leg-stop", order_type="stop_limit", status="canceled", qty=196)
    alpaca = _Alpaca(
        orders=[_parent("ord-121", qty=196, price=330.45, legs=[tp_leg, stop_leg])]
    )

    out = await Reconciler(alpaca=alpaca, trades=trades).run_once()

    assert out["exits_closed"] == 1
    t = await trades.get(tid)
    assert t.reason == "TARGET"
    assert t.pnl == pytest.approx(round((333.617347 - 330.45) * 196, 2))
    assert t.pnl > 0


@pytest.mark.asyncio
async def test_short_entry_stop_leg_pnl_sign(db):
    """SELL entry: a stop leg fills ABOVE entry → a LOSS (sign=-1)."""
    trades, tid = await _open_pending_trade(
        db, order_id="ord-s", symbol="TSLA", side="SELL", qty=10
    )
    stop_leg = _leg(
        "leg-stop", order_type="stop", price=340.0, side="BUY",
        symbol="TSLA", qty=10,
    )
    alpaca = _Alpaca(orders=[
        _parent("ord-s", symbol="TSLA", side="SELL", qty=10,
                price=333.0, legs=[stop_leg]),
    ])

    out = await Reconciler(alpaca=alpaca, trades=trades).run_once()

    assert out["exits_closed"] == 1
    t = await trades.get(tid)
    assert t.reason == "STOP"
    assert t.pnl == pytest.approx(round((340.0 - 333.0) * 10 * -1.0, 2))
    assert t.pnl < 0


# ───────────────────────── entry-only recovery ─────────────────────────


@pytest.mark.asyncio
async def test_entry_fill_recovered_row_stays_open_until_exit(db):
    """Entry filled, both legs still working → sm_state ENTERED with the
    real entry price; the row stays OPEN."""
    trades, tid = await _open_pending_trade(db)
    tp_leg = _leg("leg-tp", order_type="limit", status="new")
    stop_leg = _leg("leg-stop", order_type="stop_limit", status="new")
    audit = _AuditRecorder()
    alpaca = _Alpaca(
        orders=[_parent("ord-123", legs=[tp_leg, stop_leg])],
        positions=[SimpleNamespace(symbol="AAPL")],
    )

    out = await Reconciler(
        alpaca=alpaca, trades=trades, audit_logger=audit
    ).run_once()

    assert out["entry_fills"] == 1
    assert out["exits_closed"] == 0
    t = await trades.get(tid)
    assert t.status == "OPEN"
    assert t.sm_state == "ENTERED"
    assert t.entry_price == pytest.approx(333.91)
    assert audit.actions() == ["RECONCILED_ENTRY_FILL"]


@pytest.mark.asyncio
async def test_partially_filled_entry_left_pending(db):
    """A partially-filled entry is NOT finalized (conservative posture)."""
    trades, tid = await _open_pending_trade(db)
    alpaca = _Alpaca(
        orders=[_parent("ord-123", status="partially_filled", legs=[])],
        positions=[SimpleNamespace(symbol="AAPL")],
    )

    out = await Reconciler(alpaca=alpaca, trades=trades).run_once()

    assert out["entry_fills"] == 0
    t = await trades.get(tid)
    assert t.status == "OPEN"
    assert t.sm_state == "PENDING_FILL"


@pytest.mark.asyncio
async def test_partially_filled_exit_leg_leaves_row_open(db):
    """A partially-filled exit leg does not close the trade (P.57 posture:
    the external-close path finishes it once the position is flat)."""
    trades, tid = await _open_pending_trade(db)
    partial_leg = _leg(
        "leg-stop", order_type="stop_limit", status="partially_filled",
        price=331.77,
    )
    alpaca = _Alpaca(
        orders=[_parent("ord-123", legs=[partial_leg])],
        positions=[SimpleNamespace(symbol="AAPL")],
    )

    out = await Reconciler(alpaca=alpaca, trades=trades).run_once()

    assert out["entry_fills"] == 1  # entry itself recovered fine
    assert out["exits_closed"] == 0
    t = await trades.get(tid)
    assert t.status == "OPEN"


# ───────────────────── never-filled needs broker evidence ─────────────────────


@pytest.mark.asyncio
async def test_terminal_no_fill_marked_canceled_with_audit(db):
    """An expired resting limit with ZERO fill → CANCELED/NEVER_FILLED,
    audited with the broker's status as evidence."""
    trades, tid = await _open_pending_trade(db)
    audit = _AuditRecorder()
    alpaca = _Alpaca(orders=[
        _parent("ord-123", status="expired", price=None, filled_at=None),
    ])

    out = await Reconciler(
        alpaca=alpaca, trades=trades, audit_logger=audit
    ).run_once()

    assert out["canceled"] == 1
    t = await trades.get(tid)
    assert t.status == "CANCELED"
    assert t.reason == "NEVER_FILLED"
    assert t.pnl is None
    acts = audit.actions()
    assert acts == ["TRADE_MARKED_NEVER_FILLED"]
    assert audit.rows[0][1]["order_status"] == "expired"


@pytest.mark.asyncio
async def test_rejected_order_reason_is_order_rejected(db):
    trades, tid = await _open_pending_trade(db)
    alpaca = _Alpaca(orders=[
        _parent("ord-123", status="rejected", price=None, filled_at=None),
    ])

    out = await Reconciler(alpaca=alpaca, trades=trades).run_once()

    assert out["canceled"] == 1
    t = await trades.get(tid)
    assert t.reason == "ORDER_REJECTED"


@pytest.mark.asyncio
async def test_pending_order_missing_from_window_left_open(db):
    """No order record → no evidence → the row must stay OPEN (the old
    sm_state-only stamp is dead). Also pins the once-per-trade warn set."""
    trades, tid = await _open_pending_trade(db)
    rec = Reconciler(alpaca=_Alpaca(), trades=trades)

    out1 = await rec.run_once()
    out2 = await rec.run_once()

    assert out1["canceled"] == 0 and out2["canceled"] == 0
    t = await trades.get(tid)
    assert t.status == "OPEN"
    assert t.sm_state == "PENDING_FILL"
    assert rec._warned_missing_order == {tid}


@pytest.mark.asyncio
async def test_working_resting_limit_left_open(db):
    """A still-working ('new') entry order stays OPEN — it may yet fill."""
    trades, tid = await _open_pending_trade(db)
    alpaca = _Alpaca(orders=[
        _parent("ord-123", status="new", price=None, filled_at=None),
    ])

    out = await Reconciler(alpaca=alpaca, trades=trades).run_once()

    assert out["canceled"] == 0
    t = await trades.get(tid)
    assert t.status == "OPEN"


# ───────────────────── Direction-1 external-fill audit ─────────────────────


@pytest.mark.asyncio
async def test_direction1_ingest_emits_external_fill_audit(db):
    """A foreign filled order (no local row) is ingested AND audited as
    external account activity."""
    trades = TradesRepo(db)
    audit = _AuditRecorder()
    foreign = _parent("foreign-1", symbol="SPY", side="BUY", qty=122,
                      price=752.30459)
    alpaca = _Alpaca(orders=[foreign])

    out = await Reconciler(
        alpaca=alpaca, trades=trades, audit_logger=audit
    ).run_once()

    assert out["inserted"] == 1
    rows = [t for t in await trades.list_recent(limit=10)
            if t.alpaca_order_id == "foreign-1"]
    assert len(rows) == 1 and rows[0].source == "RECONCILED"
    assert audit.actions() == ["RECONCILED_EXTERNAL_FILL"]
    assert audit.rows[0][1]["symbol"] == "SPY"


@pytest.mark.asyncio
async def test_audit_logger_none_does_not_crash(db):
    """Every P.80 path must run cleanly with audit_logger=None."""
    trades, _tid = await _open_pending_trade(db)
    stop_leg = _leg("leg-stop", order_type="stop_limit", price=331.77)
    foreign = _parent("foreign-2", symbol="SPY", side="SELL", qty=122,
                      price=741.02)
    alpaca = _Alpaca(orders=[
        _parent("ord-123", legs=[stop_leg]),
        foreign,
    ])

    out = await Reconciler(alpaca=alpaca, trades=trades).run_once()

    assert out["exits_closed"] == 1
    assert out["inserted"] == 1
    assert out["errors"] == 0


# ─────────────────── leg-type inference fallback ───────────────────


@pytest.mark.asyncio
async def test_leg_without_order_type_inferred_from_price(db):
    """A filled leg with no order_type metadata still classifies: above a
    BUY entry = TARGET (profitable side)."""
    trades, tid = await _open_pending_trade(db)
    leg = _leg("leg-x", order_type=None, price=336.5)
    alpaca = _Alpaca(orders=[_parent("ord-123", legs=[leg])])

    out = await Reconciler(alpaca=alpaca, trades=trades).run_once()

    assert out["exits_closed"] == 1
    t = await trades.get(tid)
    assert t.reason == "TARGET"
    assert t.pnl > 0
