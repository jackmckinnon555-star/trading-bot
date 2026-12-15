"""P.95 A4 — the LIVE risk gate must price the bracket the BROKER gets.

Two coupled defects, both found by the pre-real-money audit:

1. `_live_ceilings_block` computed `proposed_dollar_risk` from the RAW
   `plan.stop_price`, but `enforce_bracket_sides` — which can replace a
   wrong-side stop with a far wider tier guardrail — ran AFTER the gate.
   A BUY at $50.00 carrying a wrong-side stop of $50.05 (which clears the
   `|entry-stop| >= $0.01` sanity check) shows the gate $0.05/share of
   risk while the broker receives a stop near $48.75 — a 25x
   understatement. The same raw value fed the persisted daily counter, so
   it compounded across the session. `bracket_guard.py`'s own header
   records wrong-side stops occurring ~50x/day historically, so the
   precondition is not hypothetical.

2. (N1) The trade ROW and the websocket broadcast recorded
   `plan.stop_price`/`plan.target_price` while the broker got
   `levels.stop`/`levels.target`. A column named `stop_price` held a stop
   that did not exist at the broker — and any realized-R attribution
   built on it inherited the fiction.

Expectations here are computed by CALLING `enforce_bracket_sides`, never
by hardcoding $48.75, so these tests keep meaning if the guardrail tiers
are ever retuned.
"""
from __future__ import annotations

import pytest

from app.modules.risk.bracket_guard import enforce_bracket_sides
from app.modules.risk.live_ceilings import LiveCeilingConfig

from tests.unit._live_executor_harness import (
    live_executor,
    live_plan,
    live_submit,
)

# A wrong-side stop for a LONG: above entry, but far enough above that the
# `|entry - stop| >= $0.01` sanity check at paper.py passes.
_ENTRY = 50.00
_WRONG_SIDE_STOP = 50.05


def _repaired():
    return enforce_bracket_sides(
        "BUY", _ENTRY, _WRONG_SIDE_STOP, _ENTRY * 1.1,
        stop_limit=_WRONG_SIDE_STOP * 0.99,
    )


def test_the_precondition_holds_a_wrong_side_stop_really_is_repaired_wider():
    """Guard the guard: if this ever stops being true the tests below are
    vacuous rather than failing, so assert it explicitly."""
    lv = _repaired()
    assert lv.repaired, "expected the wrong-side stop to be repaired"
    assert lv.stop < _ENTRY, "a BUY stop must end up below entry"
    raw_risk = abs(_ENTRY - _WRONG_SIDE_STOP)
    real_risk = abs(_ENTRY - lv.stop)
    assert real_risk > raw_risk * 5, (
        f"repair should widen risk materially: raw={raw_risk} real={real_risk}"
    )


@pytest.mark.asyncio
async def test_wrong_side_stop_is_priced_at_the_repaired_distance():
    """The order must be REFUSED on the risk the broker will actually carry.

    Sized so the RAW risk sits under the daily cap and the REPAIRED risk
    sits over it — the exact window where the pre-fix gate waved through an
    order 25x larger than it believed.
    """
    lv = _repaired()
    qty = 100
    raw_risk = qty * abs(_ENTRY - _WRONG_SIDE_STOP)      # ~$5
    real_risk = qty * abs(_ENTRY - lv.stop)              # ~$125
    cap = (raw_risk + real_risk) / 2                     # between the two

    ex = live_executor(
        equity=1_000_000.0,  # keep position-value/qty caps out of the way
        live_ceilings=LiveCeilingConfig(
            max_daily_dollar_risk_abs=cap,
            max_daily_risk_pct=1.0,
            max_position_pct=1.0,
            max_qty_per_trade=10_000,
        ),
    )
    res = await live_submit(
        ex, live_plan(entry=_ENTRY, stop=_WRONG_SIDE_STOP, qty=qty)
    )

    assert res is None, (
        "the order was priced on the raw stop and let through; the broker "
        f"would have carried ${real_risk:.2f} of risk against a ${cap:.2f} cap"
    )
    assert any("daily_dollar_risk" in r for r in ex.last_block_reasons), (
        ex.last_block_reasons
    )
    assert ex.alpaca.submit_bracket.await_count == 0


@pytest.mark.asyncio
async def test_daily_counter_increments_by_the_repaired_risk():
    """The counter that survives a restart must also record broker truth,
    or the understatement compounds across the session."""
    lv = _repaired()
    qty = 100
    ex = live_executor(
        equity=1_000_000.0,
        live_ceilings=LiveCeilingConfig(
            max_daily_risk_pct=1.0,
            max_position_pct=1.0,
            max_qty_per_trade=10_000,
        ),
    )
    assert await live_submit(
        ex, live_plan(entry=_ENTRY, stop=_WRONG_SIDE_STOP, qty=qty)
    ) is not None

    # P.100 C7 — the counter now books the WORST entry the broker can pay
    # (the order goes out as a marketable limit), so it can never
    # under-record what the order could cost...
    from app.modules.executor.paper import PaperExecutor

    worst = PaperExecutor.worst_case_entry("BUY", _ENTRY)
    booked = qty * abs(worst - lv.stop)
    assert booked > qty * abs(_ENTRY - lv.stop)
    assert ex._live_risk_today == pytest.approx(booked, rel=1e-6)

    persisted = ex._engine_state_repo.data[ex.LIVE_COUNTERS_KEY]
    assert persisted["risk"] == pytest.approx(booked, rel=1e-6)

    # ...and is TRUED UP to the real fill, so a day of good fills does not
    # exhaust the daily risk budget on risk that was never taken.
    oid = next(iter(ex._live_risk_booked))
    await ex._true_up_live_risk(oid, _ENTRY)
    assert ex._live_risk_today == pytest.approx(
        qty * abs(_ENTRY - lv.stop), rel=1e-6
    )


@pytest.mark.asyncio
async def test_persisted_row_and_broadcast_match_the_broker_bracket():
    """N1 — `trades.stop_price` must be the stop that exists at Alpaca."""

    class _Bus:
        def __init__(self):
            self.frames: list[tuple[str, dict]] = []

        def publish(self, topic, payload):
            self.frames.append((topic, payload))

    bus = _Bus()
    ex = live_executor(
        equity=1_000_000.0,
        broadcaster=bus,
        live_ceilings=LiveCeilingConfig(
            max_daily_risk_pct=1.0,
            max_position_pct=1.0,
            max_qty_per_trade=10_000,
        ),
    )
    assert await live_submit(
        ex, live_plan(entry=_ENTRY, stop=_WRONG_SIDE_STOP, qty=100)
    ) is not None

    lv = _repaired()
    req = ex.alpaca.submit_bracket.await_args.args[0]
    row = ex.trades.insert.await_args.args[0]

    assert req.stop_price == pytest.approx(lv.stop)
    assert row["stop_price"] == pytest.approx(lv.stop), (
        "the persisted row records a stop the broker does not hold"
    )
    assert row["target_price"] == pytest.approx(lv.target)

    frame = next(p for t, p in bus.frames if t == "TRADES")
    assert frame["stop_price"] == pytest.approx(lv.stop)
    assert frame["target_price"] == pytest.approx(lv.target)


@pytest.mark.asyncio
async def test_a_valid_bracket_is_numerically_unchanged():
    """The happy path must not drift — this is the regression guard on the
    refactor itself, not on the bug."""
    ex = live_executor(
        live_ceilings=LiveCeilingConfig(
            max_daily_risk_pct=1.0,
            max_position_pct=1.0,
            max_qty_per_trade=10_000,
        ),
    )
    plan = live_plan(entry=10.0, stop=9.5, target=11.0, qty=100)
    assert await live_submit(ex, plan) is not None

    lv = enforce_bracket_sides(
        "BUY", 10.0, 9.5, 11.0, stop_limit=plan.stop_limit_price
    )
    assert not lv.repaired
    row = ex.trades.insert.await_args.args[0]
    assert row["stop_price"] == pytest.approx(9.5)
    assert row["target_price"] == pytest.approx(11.0)
    # P.100 C7 — booked at the worst entry the broker can pay, then trued
    # up to the real fill (the bracket itself is unchanged, which is what
    # this test guards).
    from app.modules.executor.paper import PaperExecutor

    worst = PaperExecutor.worst_case_entry("BUY", 10.0)
    assert ex._live_risk_today == pytest.approx(100 * (worst - 9.5))
    await ex._true_up_live_risk(next(iter(ex._live_risk_booked)), 10.0)
    assert ex._live_risk_today == pytest.approx(100 * 0.5)
