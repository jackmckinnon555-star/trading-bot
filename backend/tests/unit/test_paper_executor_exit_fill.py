"""P.50.E1 — PaperExecutor exit-leg handling.

Regression context: DemoBroker bracket exits (stop / target / max-hold /
close-all) re-emit the SAME order_id with the OPPOSITE side. Before the
fix, `handle_fill` had no exit branch — every fill fell through to the
entry path, so the exit fill OVERWROTE entry_price with the exit price
and the row stayed OPEN forever (the P.46.D stuck-demo-trades incident).
`pnl` was therefore never written and `realized_pnl_today()` summed an
empty set — the DailyLossBreaker stayed blind to realized losses even
after P.50.B1 made the method real.

These tests drive the PRODUCTION close path (entry fill → exit fill
through handle_fill, plus executor.close()) and assert the row closes
with correct pnl AND that realized_pnl_today() sees it.
"""
from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.db.repos.slippage_repo import SlippageRepo
from app.db.repos.trades_repo import TradesRepo
from app.modules.executor.paper import PaperExecutor
from app.modules.market_data.models import Fill
from app.modules.risk.sizing import OrderPlan


class _FakeOrder:
    def __init__(self, order_id: str) -> None:
        self.id = order_id


class _FakeAlpaca:
    """Submit returns a fixed order id; close_position optionally replays
    the exit fill through the executor (mirrors DemoBroker's synchronous
    fill emission)."""

    def __init__(self) -> None:
        self.order_id = "demo-test-1"
        self.on_close = None  # async callable invoked by close_position

    async def submit_bracket(self, req):
        return _FakeOrder(self.order_id)

    # P.90 A3 — PAPER submits pass through the paper-ceilings gate,
    # which fail-safes (blocks) on a broken account read.
    async def get_account(self):
        from types import SimpleNamespace
        return SimpleNamespace(equity=10_000_000.0)

    async def close_position(self, symbol, qty=None):
        if self.on_close is not None:
            await self.on_close(symbol)


def _plan(side: str = "BUY") -> OrderPlan:
    return OrderPlan(
        symbol="AAPL",
        side=side,
        qty=10,
        entry_price=100.0,
        stop_price=98.0,
        target_price=104.0,
        stop_limit_price=97.9,
        max_hold_seconds=3600,
        price_tier="MID",
        atr_stop_mult=1.5,
        atr_target_mult=3.0,
        hold_mult=1.0,
        binding_cap="risk",
    )


def _fill(
    order_id: str,
    *,
    side: str,
    price: float,
    leg: str | None,
    qty: int = 10,
) -> Fill:
    return Fill(
        order_id=order_id,
        client_order_id="coid-1",
        symbol="AAPL",
        side=side,
        qty=qty,
        price=price,
        ts=datetime.now(UTC),
        leg=leg,
    )


async def _submit(executor: PaperExecutor, side: str = "BUY"):
    res = await executor.submit(
        _plan(side), signal_score=0.7, signal_tags=["test"], regime="BULL"
    )
    assert res is not None
    return res


@pytest.fixture
def executor(db):
    trades = TradesRepo(db)
    slippage = SlippageRepo(db)
    alpaca = _FakeAlpaca()
    ex = PaperExecutor(
        alpaca=alpaca, trades=trades, slippage=slippage, mode="DEMO"
    )
    return ex, trades, alpaca


@pytest.mark.asyncio
async def test_take_profit_exit_closes_with_pnl(executor):
    ex, trades, alpaca = executor
    res = await _submit(ex)

    # Entry fill (same side) — must NOT close the trade.
    await ex.handle_fill(
        _fill(alpaca.order_id, side="BUY", price=100.0, leg="entry"),
        signal_price=100.0,
    )
    t = await trades.get(res.trade_id)
    assert t.status == "OPEN"
    assert t.entry_price == pytest.approx(100.0)

    # Target exit: same order_id, flipped side, leg tag.
    await ex.handle_fill(
        _fill(alpaca.order_id, side="SELL", price=104.0, leg="take_profit"),
        signal_price=None,
    )
    t = await trades.get(res.trade_id)
    assert t.status == "CLOSED"
    assert t.sm_state == "CLOSED"
    assert t.entry_price == pytest.approx(100.0)  # NOT overwritten
    assert t.exit_price == pytest.approx(104.0)
    assert t.pnl == pytest.approx(40.0)  # (104-100)*10
    assert t.pnl_pct == pytest.approx(0.04)
    assert t.reason == "TARGET"
    assert t.exit_time is not None

    # THE audit-prescribed assertion: the production close path feeds
    # realized_pnl_today() (which the breaker + equity writer consume).
    assert await trades.realized_pnl_today() == pytest.approx(40.0)


@pytest.mark.asyncio
async def test_stop_loss_exit_records_negative_pnl(executor):
    ex, trades, alpaca = executor
    res = await _submit(ex)
    await ex.handle_fill(
        _fill(alpaca.order_id, side="BUY", price=100.0, leg="entry"),
        signal_price=100.0,
    )
    await ex.handle_fill(
        _fill(alpaca.order_id, side="SELL", price=98.0, leg="stop_loss"),
        signal_price=None,
    )
    t = await trades.get(res.trade_id)
    assert t.status == "CLOSED"
    assert t.pnl == pytest.approx(-20.0)
    assert t.reason == "STOP"
    assert await trades.realized_pnl_today() == pytest.approx(-20.0)


@pytest.mark.asyncio
async def test_flipped_side_with_no_leg_closes(executor):
    """Max-hold / manual close-all exits carry leg=None — the flipped
    side alone must trigger the exit branch."""
    ex, trades, alpaca = executor
    res = await _submit(ex)
    await ex.handle_fill(
        _fill(alpaca.order_id, side="BUY", price=100.0, leg="entry"),
        signal_price=100.0,
    )
    await ex.handle_fill(
        _fill(alpaca.order_id, side="SELL", price=101.5, leg=None),
        signal_price=None,
    )
    t = await trades.get(res.trade_id)
    assert t.status == "CLOSED"
    assert t.pnl == pytest.approx(15.0)
    assert t.reason == "CLOSE"


@pytest.mark.asyncio
async def test_short_side_pnl_sign(executor):
    """SELL entry: profit when exit price is BELOW entry."""
    ex, trades, alpaca = executor
    res = await _submit(ex, side="SELL")
    await ex.handle_fill(
        _fill(alpaca.order_id, side="SELL", price=100.0, leg="entry"),
        signal_price=100.0,
    )
    await ex.handle_fill(
        _fill(alpaca.order_id, side="BUY", price=97.0, leg="take_profit"),
        signal_price=None,
    )
    t = await trades.get(res.trade_id)
    assert t.status == "CLOSED"
    assert t.pnl == pytest.approx(30.0)  # (97-100)*10*-1


@pytest.mark.asyncio
async def test_close_does_not_clobber_fill_computed_pnl(executor):
    """executor.close() in DEMO: close_position synchronously emits the
    exit fill (handle_fill closes with pnl). close() must NOT overwrite
    the computed reason/pnl with a bare MANUAL stamp."""
    ex, trades, alpaca = executor
    res = await _submit(ex)
    await ex.handle_fill(
        _fill(alpaca.order_id, side="BUY", price=100.0, leg="entry"),
        signal_price=100.0,
    )

    async def _emit_exit(symbol):
        await ex.handle_fill(
            _fill(alpaca.order_id, side="SELL", price=102.0, leg=None),
            signal_price=None,
        )

    alpaca.on_close = _emit_exit
    ok = await ex.close(res.trade_id, reason="MANUAL")
    assert ok is True
    t = await trades.get(res.trade_id)
    assert t.status == "CLOSED"
    assert t.pnl == pytest.approx(20.0)
    assert t.exit_price == pytest.approx(102.0)
    assert t.reason == "CLOSE"  # fill-computed close, not clobbered


@pytest.mark.asyncio
async def test_close_fallback_when_no_fill_emitted(executor):
    """PAPER-style close: broker emits no synchronous fill — close()
    falls back to the bare CLOSED stamp (Reconciler refines later)."""
    ex, trades, alpaca = executor
    res = await _submit(ex)
    await ex.handle_fill(
        _fill(alpaca.order_id, side="BUY", price=100.0, leg="entry"),
        signal_price=100.0,
    )
    ok = await ex.close(res.trade_id, reason="MANUAL")
    assert ok is True
    t = await trades.get(res.trade_id)
    assert t.status == "CLOSED"
    assert t.reason == "MANUAL"


@pytest.mark.asyncio
async def test_duplicate_exit_fill_is_idempotent(executor):
    ex, trades, alpaca = executor
    res = await _submit(ex)
    await ex.handle_fill(
        _fill(alpaca.order_id, side="BUY", price=100.0, leg="entry"),
        signal_price=100.0,
    )
    await ex.handle_fill(
        _fill(alpaca.order_id, side="SELL", price=104.0, leg="take_profit"),
        signal_price=None,
    )
    # Replay the same exit — order index already popped; even if it were
    # not, status != OPEN short-circuits.
    await ex.handle_fill(
        _fill(alpaca.order_id, side="SELL", price=104.0, leg="take_profit"),
        signal_price=None,
    )
    t = await trades.get(res.trade_id)
    assert t.pnl == pytest.approx(40.0)
    assert await trades.realized_pnl_today() == pytest.approx(40.0)
