"""P.107 — `revert` must never walk the LIVE ramp FORWARD.

The defect (audit, 2/3): `POST /api/strategies/{id}/ramp/revert` declared
`weeks: int = 1` as a bare query parameter with no validation, and
`LiveRampAllocator.revert` did `started_at += timedelta(days=7 * weeks)`.
A NEGATIVE `weeks` moves `started_at` backward, which increases `days_in`
and jumps the week index forward: `?weeks=-4` takes a strategy armed today
from week 1 (0.25% per-trade risk) to week 4 (1.00%) — a 4x increase in
real-money per-trade risk, from a call whose name, log line and response
all say "reverted", with no audit row and no gate.

The clamp lives in the ALLOCATOR, not only the route, so no caller can do
it. `check_live_ceilings`' `max_risk_pct_per_trade` backstop bounded the
damage but the 4-week ramp — the one control designed to limit early
real-money exposure — was defeated entirely.
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from app.modules.strategies.live_ramp import LiveRampAllocator


def _armed_today() -> LiveRampAllocator:
    r = LiveRampAllocator()
    r.start("RSI2_REVERSION")
    return r


def test_negative_weeks_cannot_advance_the_ramp():
    r = _armed_today()
    week1 = r.current_pct("RSI2_REVERSION")

    r.revert("RSI2_REVERSION", weeks=-4)

    # It must NOT have jumped to the week-4 cap.
    assert r.current_pct("RSI2_REVERSION") <= week1


def test_zero_weeks_is_treated_as_one_not_as_a_no_op_forward_walk():
    r = _armed_today()
    before = r.states["RSI2_REVERSION"].started_at
    r.revert("RSI2_REVERSION", weeks=0)
    after = r.states["RSI2_REVERSION"].started_at
    assert after is not None and before is not None
    # Clamped to 1 → started_at moves FORWARD a week (ramp goes back).
    assert after == before + timedelta(days=7)


def test_a_normal_revert_still_walks_the_ramp_back():
    r = LiveRampAllocator()
    r.start("RSI2_REVERSION")
    st = r.states["RSI2_REVERSION"]
    # Pretend it has been running three weeks.
    st.started_at = date.today() - timedelta(days=21)
    before = r.current_pct("RSI2_REVERSION")

    r.revert("RSI2_REVERSION", weeks=1)

    assert r.current_pct("RSI2_REVERSION") <= before
    assert r.states["RSI2_REVERSION"].started_at == date.today() - timedelta(days=14)


def test_revert_on_an_unstarted_strategy_is_still_a_no_op():
    r = LiveRampAllocator()
    r.revert("NEVER_ARMED", weeks=3)
    assert r.states.get("NEVER_ARMED") is None or (
        r.states["NEVER_ARMED"].started_at is None
    )


def test_the_route_rejects_a_negative_weeks_before_it_reaches_the_allocator():
    # Defence in depth: the clamp above makes the allocator safe, but the
    # route should refuse rather than silently reinterpret the operator.
    import inspect

    from app.api.strategies import ramp_revert

    weeks = inspect.signature(ramp_revert).parameters["weeks"]
    # Pydantic v2 keeps the constraints in `metadata` as Ge/Le markers.
    bounds = {
        type(m).__name__: getattr(m, "ge", getattr(m, "le", None))
        for m in getattr(weeks.default, "metadata", [])
    }
    assert bounds.get("Ge") == 1, f"weeks must be constrained ge=1, got {bounds}"
    assert bounds.get("Le") == 52
