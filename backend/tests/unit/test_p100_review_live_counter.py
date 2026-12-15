"""P.100 review — the LIVE daily risk counter can never under-record.

C7 booked each LIVE order's risk at `worst_case_entry` (the plan price plus
the widest slippage the entry path allows) and trued it up to the real fill.
The review found three ways the counter still under-recorded:

  * C23 — the order was not priced where the counter assumed. The marketable
    limit comes off the LIVE quote with no bound against the plan (a stock that
    ran 100 -> 104 since the signal shipped a 104.05 limit carrying 3x the
    planned risk), and with no fresh quote it fell back to a MARKET order with
    no price bound at all. LIVE now refuses both.
  * C24 — a booking made on one ET day and filled after the counter rolled
    subtracted yesterday's risk from today's total.
  * C08 — the true-up fired on the FIRST partial fill and priced the whole
    order at that (usually best) price.
"""
from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tests.unit._live_executor_harness import (
    FakeEngineState,
    fresh_quote,
    live_executor,
    live_plan,
    live_submit,
)


# ───────────────────── C23 — LIVE entries must be priced ─────────────────────


@pytest.mark.asyncio
async def test_a_live_entry_with_no_fresh_quote_is_refused():
    ex = live_executor(engine_state_repo=FakeEngineState(), quote=None)
    out = await live_submit(ex, live_plan(entry=10.0, stop=9.5))
    assert out is None
    # P.100 verification V07 (deliberate update) — the refusal names its cause.
    assert ex.last_block_reasons == ["live_entry_unpriced:no_quote"]
    ex.alpaca.submit_bracket.assert_not_called()


@pytest.mark.asyncio
async def test_a_live_entry_whose_price_ran_away_is_refused():
    runaway = fresh_quote("AAPL", 10.50)  # 5% above the plan entry
    ex = live_executor(engine_state_repo=FakeEngineState(), quote=runaway)
    out = await live_submit(ex, live_plan(entry=10.0, stop=9.5, target=12.0))
    assert out is None
    assert ex.last_block_reasons and ex.last_block_reasons[0].startswith("live_entry_price_drift:")
    ex.alpaca.submit_bracket.assert_not_called()


@pytest.mark.asyncio
async def test_a_live_entry_priced_at_the_plan_goes_out_as_a_limit_and_books_worst_case():
    ex = live_executor(engine_state_repo=FakeEngineState())
    plan = live_plan(qty=100, entry=10.0, stop=9.5)
    out = await live_submit(ex, plan)
    assert out is not None
    req = ex.alpaca.submit_bracket.call_args.args[0]
    assert req.entry_type == "limit"
    booked = 100 * (ex.worst_case_entry("BUY", 10.0) - 9.5)
    assert ex._live_risk_today == pytest.approx(booked)
    # and the booking is never below what the order can actually cost
    assert ex._live_risk_today >= 100 * (req.limit_price - 9.5)


@pytest.mark.asyncio
async def test_paper_keeps_its_market_fallback():
    ex = live_executor(engine_state_repo=FakeEngineState(), quote=None, mode="PAPER")
    out = await live_submit(ex, live_plan(entry=10.0, stop=9.5))
    assert out is not None
    assert ex.alpaca.submit_bracket.call_args.args[0].entry_type == "market"


# ───────────────────── C24 / C08 — the true-up ─────────────────────


def _booked_executor(*, booked_risk=120.0, qty=100, stop=9.5, day=None):
    ex = live_executor(engine_state_repo=FakeEngineState())
    ex._roll_live_day()
    ex._live_counters_loaded = True
    ex._live_risk_today = booked_risk
    ex._live_risk_booked["ord-1"] = (booked_risk, qty, stop, day or ex._live_day)
    return ex


@pytest.mark.asyncio
async def test_a_full_fill_trues_the_booking_down_to_the_real_risk():
    ex = _booked_executor()
    await ex._true_up_live_risk("ord-1", 10.0, 100, 100)
    assert ex._live_risk_today == pytest.approx(100 * (10.0 - 9.5))
    assert "ord-1" not in ex._live_risk_booked


@pytest.mark.asyncio
async def test_a_partial_fill_keeps_the_conservative_booking():
    ex = _booked_executor()
    await ex._true_up_live_risk("ord-1", 10.0, 20, 20)
    assert ex._live_risk_today == pytest.approx(120.0)
    assert "ord-1" in ex._live_risk_booked


@pytest.mark.asyncio
async def test_partials_at_worsening_prices_true_up_at_the_blended_price():
    ex = _booked_executor(booked_risk=200.0)
    await ex._true_up_live_risk("ord-1", 10.00, 20, 20)
    await ex._true_up_live_risk("ord-1", 10.40, 80, 100)
    blended = (20 * 10.00 + 80 * 10.40) / 100
    real = 100 * (blended - 9.5)
    assert ex._live_risk_today == pytest.approx(real)
    # the first-partial price alone would have under-recorded it
    assert ex._live_risk_today > 100 * (10.00 - 9.5)


@pytest.mark.asyncio
async def test_a_fill_after_the_day_rolled_adds_todays_risk_instead_of_subtracting_yesterdays():
    # P.100 verification V06 — derive the stale day from the executor's ET
    # trading day, never the machine's local date (a UTC box between 00:00
    # and ~05:00 has local date = ET date + 1, which made this test flaky).
    ex = _booked_executor(booked_risk=200.0)
    stale = ex._live_day - timedelta(days=1)
    ex._live_risk_booked["ord-1"] = (200.0, 100, 9.5, stale)
    ex._live_risk_today = 300.0  # today's own bookings after the roll
    await ex._true_up_live_risk("ord-1", 10.0, 100, 100)
    actual = 100 * (10.0 - 9.5)
    assert ex._live_risk_today == pytest.approx(300.0 + actual)
    assert ex._live_risk_today >= 300.0


@pytest.mark.asyncio
async def test_a_legacy_three_field_booking_still_trues_up():
    ex = _booked_executor()
    ex._live_risk_booked["ord-1"] = (120.0, 100, 9.5)
    await ex._true_up_live_risk("ord-1", 10.0, 100, 100)
    assert ex._live_risk_today == pytest.approx(50.0)


@pytest.mark.asyncio
async def test_handle_fill_passes_quantities_to_the_true_up():
    import inspect

    from app.modules.executor import paper

    src = inspect.getsource(paper.PaperExecutor.handle_fill)
    assert 'getattr(fill, "order_filled_qty", None)' in src
    _ = AsyncMock  # keep import used


# ───────────────────── V07 — the refusal names its real cause ─────────────────────


@pytest.mark.asyncio
async def test_a_live_entry_whose_limit_crosses_its_own_target_says_so():
    """P.100 verification V07 — plan entry $0.80, target $0.81, fresh ask
    $0.80: the marketable limit (0.80 + 2c) sits past the target. The order
    is correctly refused, but it is a bracket problem, not a missing quote."""
    ex = live_executor(
        engine_state_repo=FakeEngineState(), quote=fresh_quote("AAPL", 0.80)
    )
    out = await live_submit(ex, live_plan(entry=0.80, stop=0.78, target=0.81, qty=100))
    assert out is None
    assert ex.last_block_reasons == ["live_entry_bracket_crossed"]
    ex.alpaca.submit_bracket.assert_not_called()


@pytest.mark.asyncio
async def test_the_three_field_entry_contract_is_unchanged():
    ex = live_executor(engine_state_repo=FakeEngineState(), quote=None)
    plan = live_plan(entry=10.0, stop=9.5)
    levels = SimpleNamespace(stop=9.5, target=11.0)
    assert await ex._entry_order_type(plan, levels) == ("market", None, None)
    assert await ex._entry_order_decision(plan, levels) == ("market", None, None, "no_quote")
