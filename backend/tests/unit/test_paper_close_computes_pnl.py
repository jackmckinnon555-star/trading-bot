"""P.56 — PAPER/LIVE close path records real pnl.

Before P.56, PAPER closes fell to a bare CLOSED stamp (no pnl /
exit_price) because the close fill returns on a NEW order id that
handle_fill can't match, and the Reconciler orphan-close did the same.
Every PAPER trade therefore closed with pnl=NULL → the dashboard P&L
read 0 with a blank graph, and the DailyLossBreaker was blind to
realized losses. These pin the fix: close() + Reconciler compute the
exit price (close-order fill → quote) and persist pnl.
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


class _Order:
    def __init__(self, oid="ord-1", filled_avg_price=None):
        self.id = oid
        self.filled_avg_price = filled_avg_price


class _PaperAlpaca:
    """PAPER-style broker: close_position returns the close order
    (optionally already filled); get_quote backstops the price."""

    def __init__(
        self, *, close_fill=None, quote_mid=None, quote_stale=False,
        quote_one_sided=False,
    ):
        self.close_fill = close_fill
        self.quote_mid = quote_mid
        self.quote_stale = quote_stale
        self.quote_one_sided = quote_one_sided

    async def submit_bracket(self, req):
        return _Order("entry-ord")

    # P.90 A3 — PAPER submits pass through the paper-ceilings gate,
    # which fail-safes (blocks) on a broken account read.
    async def get_account(self):
        return SimpleNamespace(equity=10_000_000.0)

    async def close_position(self, symbol, qty=None):
        return _Order("close-ord", filled_avg_price=self.close_fill)

    async def get_quote(self, symbol):
        if self.quote_mid is None:
            return None
        # P.71 — a stale quote (>120s old) is an ESTIMATED mark, not fresh.
        ts = datetime.now(UTC) - (timedelta(hours=2) if self.quote_stale else timedelta())
        if self.quote_one_sided:
            # P.71 — a one-sided book (Alpaca returns bid=0 after-hours /
            # halted): mid = quote_mid/2, HALF the true value. two_sided is
            # False so the exit-mark fallback must reject it (no fabricated pnl).
            return Quote(symbol=symbol, ts=ts, bid=0.0, ask=self.quote_mid)
        return Quote(symbol=symbol, ts=ts,
                     bid=self.quote_mid - 0.05, ask=self.quote_mid + 0.05)


def _plan(side="BUY"):
    return OrderPlan(
        symbol="AAPL", side=side, qty=10, entry_price=100.0,
        stop_price=98.0, target_price=104.0, stop_limit_price=97.9,
        max_hold_seconds=3600, price_tier="MID", atr_stop_mult=1.5,
        atr_target_mult=3.0, hold_mult=1.0, binding_cap="risk",
    )


async def _open_paper_trade(db, alpaca, *, entered=True):
    trades = TradesRepo(db)
    ex = PaperExecutor(
        alpaca=alpaca, trades=trades, slippage=SlippageRepo(db), mode="PAPER"
    )
    res = await ex.submit(_plan(), signal_score=0.7, signal_tags=["t"])
    assert res is not None
    if entered:
        # P.71 — simulate the entry fill (handle_fill flips sm_state→ENTERED).
        # Without this the row stays PENDING_FILL and the never-filled guard
        # would CANCEL it instead of exercising the close/exit-mark path. A
        # trade you can close is, by definition, one that entered.
        await trades.update_fields(res.trade_id, sm_state="ENTERED")
    return ex, trades, res.trade_id


@pytest.mark.asyncio
async def test_close_uses_close_order_fill_price(db):
    ex, trades, tid = await _open_paper_trade(
        db, _PaperAlpaca(close_fill=103.0)
    )
    assert await ex.close(tid, reason="MANUAL") is True
    t = await trades.get(tid)
    assert t.status == "CLOSED"
    assert t.exit_price == pytest.approx(103.0)
    assert t.pnl == pytest.approx(30.0)  # (103-100)*10
    assert t.pnl_pct == pytest.approx(0.03)
    assert await trades.realized_pnl_today() == pytest.approx(30.0)


@pytest.mark.asyncio
async def test_close_falls_back_to_quote_mid(db):
    ex, trades, tid = await _open_paper_trade(
        db, _PaperAlpaca(close_fill=None, quote_mid=97.0)
    )
    assert await ex.close(tid, reason="MAX_HOLD") is True
    t = await trades.get(tid)
    assert t.status == "CLOSED"
    assert t.exit_price == pytest.approx(97.0)
    assert t.pnl == pytest.approx(-30.0)  # (97-100)*10
    assert await trades.realized_pnl_today() == pytest.approx(-30.0)


@pytest.mark.asyncio
async def test_close_no_price_leaves_null_but_closes(db):
    ex, trades, tid = await _open_paper_trade(
        db, _PaperAlpaca(close_fill=None, quote_mid=None)
    )
    assert await ex.close(tid) is True
    t = await trades.get(tid)
    assert t.status == "CLOSED"
    assert t.pnl is None  # no quote at all → genuine last-resort NULL; logged


@pytest.mark.asyncio
async def test_close_stale_quote_records_estimated_pnl(db):
    # P.71 — when the close-fill is missing AND the only quote is STALE, record
    # an ESTIMATED mark (flagged `_EST`) rather than leaving pnl NULL — a
    # best-available mark beats under-counting realized P&L.
    ex, trades, tid = await _open_paper_trade(
        db, _PaperAlpaca(close_fill=None, quote_mid=97.0, quote_stale=True)
    )
    assert await ex.close(tid, reason="MAX_HOLD") is True
    t = await trades.get(tid)
    assert t.status == "CLOSED"
    assert t.pnl == pytest.approx(-30.0)     # (97-100)*10, from the stale mark
    assert t.exit_price == pytest.approx(97.0)
    assert t.reason == "MAX_HOLD_EST"        # flagged estimated, not a real fill
    # And it now flows into realized_pnl_today (was invisible when NULL).
    assert await trades.realized_pnl_today() == pytest.approx(-30.0)


@pytest.mark.asyncio
async def test_close_one_sided_quote_leaves_null(db):
    # P.71 review fix — a ONE-SIDED book (bid=0, ask=97) has mid=48.5, HALF the
    # true value. Using it as an exit mark would fabricate a ~-50% phantom loss
    # that feeds the DailyLossBreaker. The two-sided guard must reject it → pnl
    # stays NULL (logged), NOT a fabricated mark.
    # Open with a normal two-sided book (so the marketable-limit entry isn't
    # skipped for wide spread), THEN the book goes one-sided at close time — as
    # happens after hours / on a halt.
    alpaca = _PaperAlpaca(close_fill=None, quote_mid=97.0)
    ex, trades, tid = await _open_paper_trade(db, alpaca)
    alpaca.quote_one_sided = True
    assert await ex.close(tid, reason="MAX_HOLD") is True
    t = await trades.get(tid)
    assert t.status == "CLOSED"
    assert t.pnl is None                 # one-sided quote rejected, no fabrication
    assert t.reason == "MAX_HOLD"        # not _EST (nothing was marked)
    assert await trades.realized_pnl_today() == pytest.approx(0.0)


@pytest.mark.asyncio
async def test_close_never_filled_trade_marked_canceled(db):
    # P.71 review fix — a never-filled entry (sm_state still PENDING_FILL: the
    # marketable-limit never crossed) has no real position. Force-closing it
    # (max-hold) must CANCEL it, NOT fabricate an exit pnl against the intended
    # entry price. (entered=False keeps sm_state PENDING_FILL.)
    ex, trades, tid = await _open_paper_trade(
        db, _PaperAlpaca(close_fill=None, quote_mid=97.0), entered=False
    )
    assert await ex.close(tid, reason="MAX_HOLD") is True
    t = await trades.get(tid)
    assert t.status == "CANCELED"
    assert t.reason == "NEVER_FILLED"
    assert t.pnl is None
    # A never-filled cancel must NOT count toward realized P&L.
    assert await trades.realized_pnl_today() == pytest.approx(0.0)


@pytest.mark.asyncio
async def test_reconciler_stale_quote_records_estimated_pnl(db):
    # P.71 — same for the reconciler orphan-close: a stale mid → estimated pnl
    # + RECONCILED_EXTERNAL_EST, not a silent NULL.
    ex, trades, tid = await _open_paper_trade(db, _PaperAlpaca())

    class _ReconAlpaca:
        async def list_orders(self, *, status="all", limit=200):
            return []  # no close order to resolve → falls to the quote

        async def list_positions(self):
            return []  # orphan

        async def get_quote(self, symbol):
            return Quote(
                symbol=symbol, ts=datetime.now(UTC) - timedelta(hours=2),
                bid=101.95, ask=102.05,  # stale mid 102.0
            )

    rec = Reconciler(alpaca=_ReconAlpaca(), trades=trades)
    out = await rec.run_once()
    assert out["external_closed"] == 1
    t = await trades.get(tid)
    assert t.status == "CLOSED"
    assert t.reason == "RECONCILED_EXTERNAL_EST"
    assert t.exit_price == pytest.approx(102.0)
    assert t.pnl == pytest.approx(20.0)  # (102-100)*10


@pytest.mark.asyncio
async def test_reconciler_one_sided_quote_leaves_null(db):
    # P.71 review fix — the reconciler orphan-close must also reject a one-sided
    # book (mid = half true value) → pnl stays NULL, not a fabricated ~-50%.
    ex, trades, tid = await _open_paper_trade(db, _PaperAlpaca())

    class _ReconAlpaca:
        async def list_orders(self, *, status="all", limit=200):
            return []

        async def list_positions(self):
            return []  # orphan

        async def get_quote(self, symbol):
            # bid missing → one-sided book (mid would be 51.0, half true value).
            return Quote(symbol=symbol, ts=datetime.now(UTC), bid=0.0, ask=102.0)

    out = await Reconciler(alpaca=_ReconAlpaca(), trades=trades).run_once()
    assert out["external_closed"] == 1
    t = await trades.get(tid)
    assert t.status == "CLOSED"
    assert t.reason == "RECONCILED_EXTERNAL"   # not _EST — nothing was marked
    assert t.pnl is None


@pytest.mark.asyncio
async def test_reconciler_pending_without_evidence_left_open_no_pnl(db):
    # P.71 → P.80 — a PENDING_FILL row whose entry order can't be verified
    # (missing from the list_orders window) must NEVER be closed with a
    # fabricated pnl against its intended entry price — and (P.80) it must
    # NOT be canceled either: the old sm_state-only stamp erased genuinely-
    # filled trades whose fill events the dead stream dropped. No broker
    # evidence → the row stays OPEN, untouched.
    ex, trades, tid = await _open_paper_trade(db, _PaperAlpaca(), entered=False)

    class _ReconAlpaca:
        async def list_orders(self, *, status="all", limit=200):
            return []  # the entry order is not in the window — unverifiable

        async def list_positions(self):
            return []  # no position either

        async def get_quote(self, symbol):
            # A perfectly good two-sided quote exists — but the trade never
            # entered, so we must NOT mark an exit off it.
            return Quote(symbol=symbol, ts=datetime.now(UTC), bid=99.95, ask=100.05)

    out = await Reconciler(alpaca=_ReconAlpaca(), trades=trades).run_once()
    assert out["canceled"] == 0
    assert out["external_closed"] == 0
    t = await trades.get(tid)
    assert t.status == "OPEN"
    assert t.pnl is None
    assert t.exit_price is None


@pytest.mark.asyncio
async def test_reconciler_orphan_close_computes_pnl(db):
    # Open a PAPER trade, then reconcile against a broker that has NO
    # position for it but DOES have a filled close order at 105.
    ex, trades, tid = await _open_paper_trade(db, _PaperAlpaca())

    # P.90 B3 — stamp the close order as OURS (the own-order filter now
    # skips unprovable orders on the shared account).
    from app.modules.market_data.alpaca_client import _instance_tag

    close_order = SimpleNamespace(
        id="x", symbol="AAPL", side="sell", status="filled",
        filled_avg_price=105.0, filled_at=datetime.now(UTC),
        submitted_at=datetime.now(UTC), qty=10,
        client_order_id=f"tra-{_instance_tag()}-cafebabe0002", legs=[],
    )

    class _ReconAlpaca:
        async def list_orders(self, *, status="all", limit=200):
            return [close_order]

        async def list_positions(self):
            return []  # no position for AAPL → orphan

        async def get_quote(self, symbol):
            return None

    rec = Reconciler(alpaca=_ReconAlpaca(), trades=trades)
    out = await rec.run_once()
    assert out["external_closed"] == 1
    t = await trades.get(tid)
    assert t.status == "CLOSED"
    assert t.reason == "RECONCILED_EXTERNAL"
    assert t.exit_price == pytest.approx(105.0)
    assert t.pnl == pytest.approx(50.0)  # (105-100)*10
