"""P.103 (G1) — the reconciler only ever reconciles the running mode's book.

The trades table is ONE file across DEMO/PAPER/LIVE. Before P.103 the
reconciler's fill-sync / orphan-close pass read every OPEN row unscoped, so
the first LIVE pass after a PAPER -> LIVE switch judged the operator's stale
PAPER positions (SPY #179, IWM) against the REAL-MONEY account: no such
position there, so each PAPER row was booked CLOSED with a made-up exit
while the paper position stayed open at the paper broker. The orphan
re-adopt pass (Direction 3) likewise considered other modes' closed rows.

Each test FAILS on the pre-P.103 tree except the one labelled control.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.db.repos.trades_repo import TradesRepo
from app.modules.executor.reconciler import Reconciler

_ENTRY = datetime(2026, 9, 17, 14, 0, tzinfo=UTC)


class _Alpaca:
    """A broker with the given orders and positions and nothing else."""

    venue = "live"

    def __init__(self, *, orders=(), positions=()):
        self.orders = list(orders)
        self.positions = list(positions)

    async def list_orders(self, *, status="all", limit=200, **_k):
        return list(self.orders)

    async def list_positions(self):
        return list(self.positions)

    async def get_quote(self, symbol):
        return SimpleNamespace(bid=660.0, ask=660.2, mid=660.1, ts=datetime.now(UTC),
                               two_sided=True, is_fresh=lambda *a, **k: True)


async def _row(trades: TradesRepo, *, source: str, status: str = "OPEN",
               symbol: str = "SPY", qty: int = 1, order_id: str = "paper-ord-179") -> int:
    return await trades.insert({
        "symbol": symbol,
        "side": "BUY",
        "qty": qty,
        "entry_price": 657.0,
        "entry_time": _ENTRY.replace(tzinfo=None),
        "stop_price": 640.0,
        "target_price": 690.0,
        "status": status,
        "sm_state": "ENTERED" if status == "OPEN" else "CLOSED",
        "source": source,
        "alpaca_order_id": order_id,
        "signal_tags": ["strat:RSI2_REVERSION"],
        **({} if status == "OPEN" else {
            "exit_time": (_ENTRY + timedelta(days=1)).replace(tzinfo=None),
            "exit_price": 659.0, "pnl": 2.0, "reason": "TARGET",
        }),
    })


@pytest.mark.asyncio
async def test_a_live_pass_leaves_an_open_paper_row_untouched(db):
    """The LIVE account holds no SPY, so on the old code the PAPER row #179
    was booked CLOSED by the first LIVE pass."""
    trades = TradesRepo(db)
    tid = await _row(trades, source="PAPER")
    rec = Reconciler(alpaca=_Alpaca(), trades=trades, mode="LIVE")
    for _ in range(3):
        await rec.run_once()
    t = await trades.get(tid)
    assert t.status == "OPEN"
    assert t.exit_time is None and t.exit_price is None and t.pnl is None
    assert t.reason is None


@pytest.mark.asyncio
async def test_a_paper_pass_leaves_an_open_live_row_untouched(db):
    trades = TradesRepo(db)
    tid = await _row(trades, source="LIVE", order_id="live-ord-1")
    rec = Reconciler(alpaca=_Alpaca(), trades=trades, mode="PAPER")
    for _ in range(3):
        await rec.run_once()
    t = await trades.get(tid)
    assert t.status == "OPEN" and t.pnl is None and t.exit_time is None


@pytest.mark.asyncio
async def test_a_live_pass_never_re_opens_a_closed_paper_row(db):
    """Direction 3 (orphan re-adopt): a live SPY position of the same size,
    the row's order id seen filled, no later sale — every other guard holds,
    but the row is PAPER's and the pass is LIVE's."""
    trades = TradesRepo(db)
    tid = await _row(trades, source="PAPER", status="CLOSED", order_id="shared-id")
    order = SimpleNamespace(
        id="shared-id", symbol="SPY", side="buy", qty=1, status="filled",
        order_type="market", filled_avg_price=657.0,
        filled_at=_ENTRY, submitted_at=_ENTRY, legs=[], client_order_id="tra-x",
    )
    pos = SimpleNamespace(symbol="SPY", qty=1, avg_entry_price=657.0,
                          unrealized_pl=3.0, market_value=660.0)
    rec = Reconciler(alpaca=_Alpaca(orders=[order], positions=[pos]),
                     trades=trades, mode="LIVE")
    await rec.run_once()
    t = await trades.get(tid)
    assert t.status == "CLOSED"
    assert t.pnl == 2.0


@pytest.mark.asyncio
async def test_control_the_same_mode_row_is_still_reconciled(db):
    """Control: a LIVE row the LIVE broker shows closed by its own filled
    stop leg is still booked CLOSED with the real fill."""
    trades = TradesRepo(db)
    tid = await _row(trades, source="LIVE", order_id="live-parent")
    stop_leg = SimpleNamespace(
        id="live-stop", symbol="SPY", side="sell", qty=1, status="filled",
        order_type="stop", filled_avg_price=640.0,
        filled_at=_ENTRY + timedelta(hours=2), submitted_at=_ENTRY, legs=[],
    )
    parent = SimpleNamespace(
        id="live-parent", symbol="SPY", side="buy", qty=1, status="filled",
        order_type="market", filled_avg_price=657.0, filled_at=_ENTRY,
        submitted_at=_ENTRY, legs=[stop_leg],
    )
    rec = Reconciler(alpaca=_Alpaca(orders=[parent]), trades=trades, mode="LIVE")
    await rec.run_once()
    t = await trades.get(tid)
    assert t.status == "CLOSED"
    assert t.exit_price == pytest.approx(640.0)
