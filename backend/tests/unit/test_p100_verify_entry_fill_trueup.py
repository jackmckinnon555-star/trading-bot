"""P.100 verification V04 — the LIVE daily risk counter is trued up on
REST-recovered entry fills.

On this platform the reconciler is the fill authority (the trade-updates
stream is dead on a shared account), so a true-up that only ran on stream
fills never ran in production: every LIVE order's worst-case booking stayed
on the daily risk budget all day and later entries were refused.
"""
from __future__ import annotations

import inspect
from types import SimpleNamespace

import pytest

from app.modules.executor.reconciler import Reconciler
from tests.unit._live_executor_harness import live_executor
from tests.unit.test_p80_fill_sync import _Alpaca, _leg, _open_pending_trade, _parent
from tests.unit.test_p100_review_live_counter import FakeEngineState


class _Recorder:
    def __init__(self):
        self.calls = []

    async def __call__(self, oid, px, filled_qty, terminal):
        self.calls.append((oid, px, filled_qty, terminal))


@pytest.mark.asyncio
async def test_a_recovered_entry_fill_calls_the_true_up_hook(db):
    trades, _tid = await _open_pending_trade(db)
    alpaca = _Alpaca(
        orders=[_parent("ord-123", legs=[
            _leg("leg-tp", order_type="limit", status="new"),
            _leg("leg-stop", order_type="stop_limit", status="new"),
        ])],
        positions=[SimpleNamespace(symbol="AAPL")],
    )
    rec = Reconciler(alpaca=alpaca, trades=trades)
    hook = _Recorder()
    rec.on_entry_fill = hook
    out = await rec.run_once()
    assert out["entry_fills"] == 1
    assert hook.calls == [("ord-123", pytest.approx(333.91), 223, False)]


@pytest.mark.asyncio
async def test_a_terminal_partial_entry_passes_its_filled_qty_and_terminal(db):
    trades, _tid = await _open_pending_trade(db)
    parent = _parent("ord-123", status="canceled", filled_at=None, legs=[])
    parent.filled_qty = 80
    alpaca = _Alpaca(orders=[parent], positions=[SimpleNamespace(symbol="AAPL")])
    rec = Reconciler(alpaca=alpaca, trades=trades)
    hook = _Recorder()
    rec.on_entry_fill = hook
    await rec.run_once()
    assert hook.calls == [("ord-123", pytest.approx(333.91), 80, True)]


@pytest.mark.asyncio
async def test_a_failing_hook_never_breaks_the_pass(db):
    trades, tid = await _open_pending_trade(db)
    alpaca = _Alpaca(orders=[_parent("ord-123", legs=[])],
                     positions=[SimpleNamespace(symbol="AAPL")])
    rec = Reconciler(alpaca=alpaca, trades=trades)

    async def _boom(*a):
        raise RuntimeError("lock")

    rec.on_entry_fill = _boom
    out = await rec.run_once()
    assert out["entry_fills"] == 1
    assert (await trades.get(tid)).sm_state == "ENTERED"


def _booked(*, risk=200.0, qty=100, stop=9.0, other=150.0):
    ex = live_executor(engine_state_repo=FakeEngineState())
    ex._roll_live_day()
    ex._live_counters_loaded = True
    # another same-day booking sits on the counter too, so an `= actual`
    # overwrite would be caught as well as a sign error.
    ex._live_risk_today = risk + other
    ex._live_risk_booked["ord-1"] = (risk, qty, stop, ex._live_day)
    return ex


@pytest.mark.asyncio
async def test_a_cumulative_recovery_replaces_stream_partials():
    ex = _booked()
    await ex._true_up_live_risk("ord-1", 11.0, 40, 40)  # a stream partial
    assert "ord-1" in ex._live_risk_booked
    await ex._true_up_live_risk("ord-1", 10.0, 100, 100, cumulative=True)
    # real risk: 100 x (10 - 9) = 100, replacing the 200 booking
    assert ex._live_risk_today == pytest.approx(150.0 + 100.0)
    assert "ord-1" not in ex._live_risk_booked


@pytest.mark.asyncio
async def test_a_terminal_partial_counts_only_the_shares_that_filled():
    ex = _booked()
    await ex._true_up_live_risk("ord-1", 10.0, 80, 80, cumulative=True, terminal=True)
    assert ex._live_risk_today == pytest.approx(150.0 + 80 * 1.0)


@pytest.mark.asyncio
async def test_a_non_terminal_partial_recovery_keeps_the_booking():
    ex = _booked()
    await ex._true_up_live_risk("ord-1", 10.0, 80, 80, cumulative=True)
    assert ex._live_risk_today == pytest.approx(350.0)
    assert "ord-1" in ex._live_risk_booked


def test_both_construction_sites_wire_the_hook():
    from app import lifespan
    from app.api import settings

    assert "reconciler.on_entry_fill = _entry_fill_true_up" in inspect.getsource(lifespan)
    assert "reconciler.on_entry_fill = _entry_fill_true_up_live" in inspect.getsource(settings)
