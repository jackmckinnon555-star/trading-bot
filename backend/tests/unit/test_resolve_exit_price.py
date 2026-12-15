"""P.57 — Reconciler exit-price + rejected-order correctness.

1. `_resolve_exit_price` tie-break: the P.56 version had a trailing
   `or best_ts is None` that overwrote `best` with the LAST-iterated
   matching order whenever the first match had ts=None — so an orphan
   close could record the wrong exit price. The fix picks the genuinely
   most-recent close fill.
2. A never-filled entry (Alpaca rejected/canceled/expired the bracket
   after the OPEN row was inserted) is marked CANCELED — not CLOSED with
   a fabricated pnl off a quote against an entry price that never
   executed.
3. The orphan-close quote fallback is gated on Quote.is_fresh().
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.db.repos.slippage_repo import SlippageRepo
from app.db.repos.trades_repo import TradesRepo
from app.modules.executor.paper import PaperExecutor
from app.modules.executor.reconciler import Reconciler
from app.modules.market_data.models import Quote
from app.modules.risk.sizing import OrderPlan


def _order(price, ts, *, symbol="AAPL", side="sell", ours=True):
    # P.90 B3 — _resolve_exit_price now only considers PROVABLY-OURS
    # orders (own parent id / our tra- stamp / recorded liquidation id);
    # these fixtures stamp our instance tag so the tie-break assertions
    # keep exercising the selection logic.
    from app.modules.market_data.alpaca_client import _instance_tag

    tag = _instance_tag() if ours else "ffffffff"
    return SimpleNamespace(
        id=f"o-{symbol}-{price}",
        client_order_id=f"tra-{tag}-deadbeef",
        symbol=symbol, side=side, filled_avg_price=price,
        filled_at=ts, submitted_at=ts, legs=[],
    )


def test_resolve_exit_price_picks_most_recent():
    trade = SimpleNamespace(side="BUY", symbol="AAPL")
    t1 = datetime(2026, 6, 17, 14, 0, tzinfo=UTC)
    t2 = datetime(2026, 6, 17, 15, 0, tzinfo=UTC)
    # Most-recent (t2 → 300) must win regardless of list order.
    orders = [_order(200.0, t1), _order(300.0, t2), _order(150.0, t1)]
    assert Reconciler._resolve_exit_price(trade, orders) == pytest.approx(300.0)


def test_resolve_exit_price_all_ts_none_keeps_first():
    """Regression for the tie-break bug: when every match has ts=None the
    first match is kept (the old `or best_ts is None` tail overwrote it
    with the LAST)."""
    trade = SimpleNamespace(side="BUY", symbol="AAPL")
    orders = [_order(100.0, None), _order(200.0, None)]
    assert Reconciler._resolve_exit_price(trade, orders) == pytest.approx(100.0)


def test_resolve_exit_price_prefers_timestamped_over_tsless():
    """A ts-less first match must not block a genuinely-timestamped fill."""
    trade = SimpleNamespace(side="BUY", symbol="AAPL")
    t1 = datetime(2026, 6, 17, 15, 0, tzinfo=UTC)
    orders = [_order(105.0, None), _order(90.0, t1)]
    assert Reconciler._resolve_exit_price(trade, orders) == pytest.approx(90.0)


def test_resolve_exit_price_filters_symbol_and_side():
    trade = SimpleNamespace(side="BUY", symbol="AAPL")
    t1 = datetime(2026, 6, 17, 15, 0, tzinfo=UTC)
    orders = [
        _order(500.0, t1, symbol="MSFT"),   # wrong symbol
        _order(600.0, t1, side="buy"),       # wrong side (not the close)
        _order(105.0, t1),                   # the real close
    ]
    assert Reconciler._resolve_exit_price(trade, orders) == pytest.approx(105.0)


def test_resolve_exit_price_skips_foreign_orders():
    """P.90 B3 — on the shared account another install's SELL fill on
    the same symbol must NEVER be booked as our exit price."""
    trade = SimpleNamespace(side="BUY", symbol="AAPL")
    t1 = datetime(2026, 6, 17, 15, 0, tzinfo=UTC)
    t2 = datetime(2026, 6, 17, 16, 0, tzinfo=UTC)
    orders = [
        _order(105.0, t1),                    # ours
        _order(999.0, t2, ours=False),        # foreign, more recent
    ]
    assert Reconciler._resolve_exit_price(trade, orders) == pytest.approx(105.0)
    # Foreign-only → no price at all (quote fallback takes over).
    assert Reconciler._resolve_exit_price(
        trade, [_order(999.0, t2, ours=False)]
    ) is None


def test_resolve_exit_price_accepts_own_parent_and_liquidation_ids():
    """Legacy rows (pre-stamp) resolve via the trade's own parent order;
    this process's close_position liquidations resolve via own_ids."""
    t1 = datetime(2026, 6, 17, 15, 0, tzinfo=UTC)
    parent = _order(101.0, t1, ours=False)
    parent.id = "parent-1"
    parent.client_order_id = "legacy-no-stamp"
    trade = SimpleNamespace(side="BUY", symbol="AAPL", alpaca_order_id="parent-1")
    assert Reconciler._resolve_exit_price(trade, [parent]) == pytest.approx(101.0)

    liq = _order(102.0, t1, ours=False)
    liq.id = "liq-1"
    liq.client_order_id = ""
    trade2 = SimpleNamespace(side="BUY", symbol="AAPL")
    assert Reconciler._resolve_exit_price(
        trade2, [liq], own_ids={"liq-1"}
    ) == pytest.approx(102.0)


# ─────────────────────── DB-backed reconciler cases ───────────────────────

class _SubmitAlpaca:
    def __init__(self, order_id, symbol):
        self._id = order_id
        self._sym = symbol

    async def submit_bracket(self, req):
        return SimpleNamespace(id=self._id, legs=[])

    # P.90 A3 — PAPER submits pass through the paper-ceilings gate,
    # which fail-safes (blocks) on a broken account read.
    async def get_account(self):
        return SimpleNamespace(equity=10_000_000.0)


def _plan(symbol):
    return OrderPlan(
        symbol=symbol, side="BUY", qty=10, entry_price=100.0,
        stop_price=98.0, target_price=104.0, stop_limit_price=97.9,
        max_hold_seconds=3600, price_tier="MID", atr_stop_mult=1.5,
        atr_target_mult=3.0, hold_mult=1.0, binding_cap="risk",
    )


async def _open_trade(db, *, order_id, symbol, entered=True):
    trades = TradesRepo(db)
    ex = PaperExecutor(
        alpaca=_SubmitAlpaca(order_id, symbol), trades=trades,
        slippage=SlippageRepo(db), mode="PAPER",
    )
    res = await ex.submit(_plan(symbol), signal_score=0.7, signal_tags=["t"])
    assert res is not None
    if entered:
        # P.71 — simulate the entry fill (sm_state→ENTERED). A trade that gets
        # an exit mark must have actually entered; without this the row stays
        # PENDING_FILL and the new never-filled guard would CANCEL it.
        await trades.update_fields(res.trade_id, sm_state="ENTERED")
    return trades, res.trade_id


@pytest.mark.asyncio
async def test_rejected_order_marked_canceled_no_pnl(db):
    # A rejected entry never filled → keep it PENDING_FILL. The terminal-order
    # guard fires first (ORDER_REJECTED), before the never-filled guard.
    trades, tid = await _open_trade(db, order_id="rej-1", symbol="ZZZ", entered=False)
    rejected = SimpleNamespace(
        id="rej-1", symbol="ZZZ", side="buy", status="rejected",
        filled_avg_price=None, filled_at=None, submitted_at=datetime.now(UTC),
        qty=10,
    )

    class _Alpaca:
        async def list_orders(self, *, status="all", limit=200):
            return [rejected]

        async def list_positions(self):
            return []

        async def get_quote(self, symbol):
            # Even if a quote exists, a never-filled order must NOT get pnl.
            return Quote(symbol=symbol, ts=datetime.now(UTC),
                         bid=49.95, ask=50.05)

    out = await Reconciler(alpaca=_Alpaca(), trades=trades).run_once()
    assert out["canceled"] == 1
    assert out["external_closed"] == 0
    t = await trades.get(tid)
    assert t.status == "CANCELED"
    assert t.reason == "ORDER_REJECTED"
    assert t.pnl is None
    assert t.exit_price is None


@pytest.mark.asyncio
async def test_orphan_close_stale_quote_records_estimated_mark(db):
    # P.71.B1 — when the ONLY exit price available is a STALE quote, the
    # orphan-close now records an ESTIMATED mark (flagged `_EST`) instead of
    # leaving pnl NULL — a best-available mark beats a silent NULL that
    # under-counts realized P&L. (Superseded the P.57 skip-stale-quote rule.)
    trades, tid = await _open_trade(db, order_id="orph-1", symbol="QQQ")

    class _Alpaca:
        async def list_orders(self, *, status="all", limit=200):
            return []  # no close order to resolve a fill from

        async def list_positions(self):
            return []  # orphan

        async def get_quote(self, symbol):
            # 10 minutes old → is_fresh() False → the mark is ESTIMATED.
            return Quote(symbol=symbol, ts=datetime.now(UTC) - timedelta(minutes=10),
                         bid=199.95, ask=200.05)  # stale mid 200.0

    out = await Reconciler(alpaca=_Alpaca(), trades=trades).run_once()
    assert out["external_closed"] == 1
    t = await trades.get(tid)
    assert t.status == "CLOSED"
    assert t.reason == "RECONCILED_EXTERNAL_EST"        # flagged estimated
    assert t.exit_price == pytest.approx(200.0)          # the stale mid
    assert t.pnl == pytest.approx(1000.0)                # (200-100)*10


@pytest.mark.asyncio
async def test_orphan_close_uses_fresh_quote(db):
    trades, tid = await _open_trade(db, order_id="orph-2", symbol="QQQ")

    class _Alpaca:
        async def list_orders(self, *, status="all", limit=200):
            return []

        async def list_positions(self):
            return []

        async def get_quote(self, symbol):
            return Quote(symbol=symbol, ts=datetime.now(UTC),
                         bid=104.95, ask=105.05)  # fresh, mid 105

    out = await Reconciler(alpaca=_Alpaca(), trades=trades).run_once()
    assert out["external_closed"] == 1
    t = await trades.get(tid)
    assert t.status == "CLOSED"
    assert t.pnl == pytest.approx(50.0)  # (105-100)*10
