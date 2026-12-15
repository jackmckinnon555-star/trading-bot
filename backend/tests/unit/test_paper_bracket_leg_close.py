"""P.57 — real-Alpaca bracket child-leg exits close the trade immediately.

In PAPER, a bracket's stop-loss / take-profit legs fill on their OWN
Alpaca order ids (different from the parent) and the trade-update stream
builds the Fill with `order_id=<child id>` and NO `leg` tag. Before P.57,
`PaperExecutor._order_index` only mapped the PARENT id → trade, so a
child-leg fill hit `_order_index.get(child_id) → None` and the exit was
silently dropped — the trade only closed ~30-60s later via the
Reconciler. These tests pin the fix: submit registers the child ids, a
child-leg fill resolves to the trade and closes it with computed pnl + a
STOP/TARGET reason inferred from the bracket level, and all of the
trade's order ids are purged from the index on close.

Also covers the source-tag fix (PAPER trades tagged "PAPER", not "LIVE")
and the Quote.is_fresh staleness guard.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.db.repos.slippage_repo import SlippageRepo
from app.db.repos.trades_repo import TradesRepo
from app.modules.executor.paper import PaperExecutor
from app.modules.market_data.models import Fill, OrderRef, Quote
from app.modules.risk.sizing import OrderPlan

PARENT_ID = "parent-1"
TP_ID = "leg-tp-1"
SL_ID = "leg-sl-1"


def _bracket_order(side: str = "BUY", qty: int = 10) -> OrderRef:
    """A mapped bracket OrderRef with two child legs carrying their own
    ids (mirrors AlpacaClient._map_order's nested-leg parsing)."""
    exit_side = "SELL" if side == "BUY" else "BUY"
    now = datetime.now(UTC)
    leg = lambda lid: OrderRef(  # noqa: E731
        id=lid, client_order_id="", symbol="AAPL", side=exit_side,
        qty=qty, status="new", submitted_at=now,
    )
    return OrderRef(
        id=PARENT_ID, client_order_id="coid-1", symbol="AAPL", side=side,
        qty=qty, status="new", submitted_at=now, legs=[leg(TP_ID), leg(SL_ID)],
    )


class _BracketAlpaca:
    def __init__(self, side: str = "BUY", venue: str | None = None) -> None:
        self._side = side
        # P.91 Batch 3 — the executor asserts its broker's venue matches its
        # mode (LIVE needs a live-venue client). Unset → unknown → the PAPER
        # path tolerates it, LIVE refuses; the LIVE test passes venue="live".
        if venue is not None:
            self.venue = venue

    async def submit_bracket(self, req):
        return _bracket_order(self._side)

    async def close_position(self, symbol, qty=None):
        return None

    async def get_quote(self, symbol):
        # P.100 review C23 — a fresh quote at the plan entry (100.0): a LIVE
        # entry with no quote to bound its price is now refused.
        from tests.unit._live_executor_harness import fresh_quote

        return fresh_quote(symbol, 100.0)

    async def get_account(self):
        # P.60.F — LIVE ceilings gate reads the account at submit.
        from types import SimpleNamespace

        return SimpleNamespace(equity=100_000.0)

    async def list_positions(self):
        return []


def _plan(side: str = "BUY") -> OrderPlan:
    """A CORRECTLY-SIDED bracket for `side`.

    P.95 A4 — this used to hand a SELL plan a long-shaped bracket (stop
    BELOW entry, target ABOVE), contradicting its own call-site comment.
    That went unnoticed while the persisted row carried the raw plan; now
    that the row records the bracket the BROKER holds, `enforce_bracket_
    sides` correctly inverts it and the reason inference follows the real
    levels. Give each side a valid bracket instead of asserting on a
    repaired one.
    """
    if side == "SELL":
        # short: stop ABOVE entry, take-profit BELOW
        return OrderPlan(
            symbol="AAPL", side=side, qty=10, entry_price=100.0,
            stop_price=102.0, target_price=96.0, stop_limit_price=102.1,
            max_hold_seconds=3600, price_tier="MID", atr_stop_mult=1.5,
            atr_target_mult=3.0, hold_mult=1.0, binding_cap="risk",
        )
    return OrderPlan(
        symbol="AAPL", side=side, qty=10, entry_price=100.0,
        stop_price=98.0, target_price=104.0, stop_limit_price=97.9,
        max_hold_seconds=3600, price_tier="MID", atr_stop_mult=1.5,
        atr_target_mult=3.0, hold_mult=1.0, binding_cap="risk",
    )


def _fill(order_id: str, *, side: str, price: float, qty: int = 10) -> Fill:
    # leg=None — exactly how AlpacaClient._on_trade_update builds child-leg
    # fills (it never sets `leg`).
    return Fill(
        order_id=order_id, client_order_id="coid-1", symbol="AAPL",
        side=side, qty=qty, price=price, ts=datetime.now(UTC), leg=None,
    )


async def _open(db, *, mode: str = "PAPER", side: str = "BUY"):
    from tests.unit._live_lock_fakes import OpenLiveLock

    trades = TradesRepo(db)
    ex = PaperExecutor(
        alpaca=_BracketAlpaca(side, venue=("live" if mode == "LIVE" else None)),
        trades=trades,
        slippage=SlippageRepo(db), mode=mode,
        # P.91 — LIVE submits pass the six-gate lock first; these tests pin
        # the child-leg + source-tag mechanics, so inject an all-passing lock.
        live_lock=OpenLiveLock(),
    )
    res = await ex.submit(_plan(side), signal_score=0.7, signal_tags=["t"])
    assert res is not None
    return ex, trades, res.trade_id


@pytest.mark.asyncio
async def test_submit_registers_child_legs(db):
    ex, _trades, tid = await _open(db)
    # Parent + both child legs resolve to the trade.
    assert ex._order_index[PARENT_ID] == tid
    assert ex._order_index[TP_ID] == tid
    assert ex._order_index[SL_ID] == tid
    # Only the child legs are flagged as bracket legs.
    assert ex._leg_ids == {TP_ID, SL_ID}
    assert ex._trade_order_ids[tid] == {PARENT_ID, TP_ID, SL_ID}


@pytest.mark.asyncio
async def test_take_profit_child_leg_closes_immediately(db):
    ex, trades, tid = await _open(db)
    # Entry fill on the PARENT id (same side) — must not close.
    await ex.handle_fill(_fill(PARENT_ID, side="BUY", price=100.0),
                         signal_price=100.0)
    assert (await trades.get(tid)).status == "OPEN"

    # Take-profit child-leg fill: child id, flipped side, leg=None, near 104.
    await ex.handle_fill(_fill(TP_ID, side="SELL", price=104.0),
                         signal_price=None)
    t = await trades.get(tid)
    assert t.status == "CLOSED"
    assert t.exit_price == pytest.approx(104.0)
    assert t.pnl == pytest.approx(40.0)  # (104-100)*10
    assert t.reason == "TARGET"  # inferred from nearest bracket level
    # Index fully purged — no parent or sibling leg id lingers.
    assert PARENT_ID not in ex._order_index
    assert TP_ID not in ex._order_index
    assert SL_ID not in ex._order_index
    assert ex._leg_ids == set()
    assert tid not in ex._trade_order_ids
    assert await trades.realized_pnl_today() == pytest.approx(40.0)


@pytest.mark.asyncio
async def test_stop_loss_child_leg_reason(db):
    ex, trades, tid = await _open(db)
    await ex.handle_fill(_fill(PARENT_ID, side="BUY", price=100.0),
                         signal_price=100.0)
    await ex.handle_fill(_fill(SL_ID, side="SELL", price=98.0),
                         signal_price=None)
    t = await trades.get(tid)
    assert t.status == "CLOSED"
    assert t.pnl == pytest.approx(-20.0)
    assert t.reason == "STOP"  # nearest the stop level


@pytest.mark.asyncio
async def test_short_bracket_child_leg(db):
    # SELL entry → child legs are BUY. Take-profit BELOW entry (96), stop
    # ABOVE it (102) — a correctly-sided short bracket.
    ex, trades, tid = await _open(db, side="SELL")
    await ex.handle_fill(_fill(PARENT_ID, side="SELL", price=100.0),
                         signal_price=100.0)
    await ex.handle_fill(_fill(TP_ID, side="BUY", price=96.0),
                         signal_price=None)
    t = await trades.get(tid)
    assert t.status == "CLOSED"
    # short pnl: (96-100)*10*-1 = +40 — covering below the entry is the
    # WIN side for a short. Reason follows the nearest level: 96 == target.
    assert t.pnl == pytest.approx(40.0)
    assert t.reason == "TARGET"


@pytest.mark.asyncio
async def test_parent_id_flipped_close_stays_CLOSE(db):
    """A flipped-side fill on the PARENT id (max-hold / manual close-all,
    e.g. DemoBroker) is NOT a bracket child leg → reason stays CLOSE."""
    ex, trades, tid = await _open(db)
    await ex.handle_fill(_fill(PARENT_ID, side="BUY", price=100.0),
                         signal_price=100.0)
    await ex.handle_fill(_fill(PARENT_ID, side="SELL", price=101.5),
                         signal_price=None)
    t = await trades.get(tid)
    assert t.status == "CLOSED"
    assert t.reason == "CLOSE"
    assert t.pnl == pytest.approx(15.0)


@pytest.mark.asyncio
async def test_partial_child_leg_fill_leaves_trade_open(db):
    """P.57 review fix: a PARTIAL stop/target fill (fill.qty < trade.qty)
    must NOT close the trade or drop the order id — the Reconciler closes
    it later with the blended exit. A subsequent full-size fill closes it."""
    ex, trades, tid = await _open(db)
    await ex.handle_fill(_fill(PARENT_ID, side="BUY", price=100.0),
                         signal_price=100.0)
    # Partial take-profit fill: only 4 of 10 shares.
    await ex.handle_fill(_fill(TP_ID, side="SELL", price=104.0, qty=4),
                         signal_price=None)
    t = await trades.get(tid)
    assert t.status == "OPEN"          # not closed on a partial
    assert t.pnl is None               # no pnl booked yet
    assert ex._order_index.get(TP_ID) == tid  # id still registered
    # The completing fill (full size) finalizes the close.
    await ex.handle_fill(_fill(TP_ID, side="SELL", price=104.0, qty=10),
                         signal_price=None)
    t = await trades.get(tid)
    assert t.status == "CLOSED"
    assert t.pnl == pytest.approx(40.0)  # priced on the full 10 shares
    assert t.reason == "TARGET"


@pytest.mark.asyncio
async def test_close_keeps_index_when_persist_fails(db):
    """P.57 review fix: if close()'s DB persist raises, the order ids must
    stay registered (the row is still OPEN) instead of being orphaned."""
    ex, trades, tid = await _open(db)
    await ex.handle_fill(_fill(PARENT_ID, side="BUY", price=100.0),
                         signal_price=100.0)

    calls = {"n": 0}

    async def _boom(trade_id, **fields):
        calls["n"] += 1
        raise RuntimeError("db down")

    # P.102 — close() persists through the conditional `close_if_open`.
    trades.close_if_open = _boom  # type: ignore[assignment]
    ok = await ex.close(tid, reason="MANUAL")
    del trades.close_if_open
    assert ok is False
    assert calls["n"] == 1
    # Index NOT purged — the trade can still be resolved/retried.
    assert ex._order_index.get(PARENT_ID) == tid
    t = await trades.get(tid)
    assert t.status == "OPEN"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode,expected",
    [("PAPER", "PAPER"), ("LIVE", "LIVE"), ("DEMO", "DEMO")],
)
async def test_source_tagging(db, mode, expected):
    _ex, trades, tid = await _open(db, mode=mode)
    assert (await trades.get(tid)).source == expected


def test_quote_is_fresh():
    now = datetime.now(UTC)
    fresh = Quote(symbol="AAPL", ts=now, bid=99.95, ask=100.05)
    assert fresh.is_fresh() is True
    stale = Quote(
        symbol="AAPL", ts=now - timedelta(minutes=10), bid=99.95, ask=100.05
    )
    assert stale.is_fresh() is False
    # Zero/negative mid is never fresh, even with a current ts.
    crossed = Quote(symbol="AAPL", ts=now, bid=0.0, ask=0.0)
    assert crossed.is_fresh() is False
    # Naive ts is treated as UTC.
    naive = Quote(
        symbol="AAPL", ts=now.replace(tzinfo=None), bid=99.95, ask=100.05
    )
    assert naive.is_fresh() is True
