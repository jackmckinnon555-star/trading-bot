"""P.97 B1 — the operator sleeve-lock writes through to sizing.

Before P.97, `POST /api/strategies/{id}/sleeve/lock` wrote only the
SleeveAllocator's `_operator_locks` dict — which nothing on the sizing
path consulted (the sizer reads `slot.strategy.sleeve_pct` via
`_sleeve_risk_multiplier`). The lock was display-only.

Pins:
  * a lock BELOW the design sleeve sets `slot.strategy.sleeve_pct` and
    measurably shrinks the sizer multiplier;
  * a lock ABOVE the design sleeve is CLAMPED to design (the [0,1]
    relative-to-base contract — the allocator can only cut, never
    up-size) and the response says so;
  * unlock restores the design sleeve;
  * both actions audit; an unknown strategy still records the allocator
    lock but reports `applied_to_slot: false`.

Handlers are exercised directly (SimpleNamespace request harness — the
established pattern for this router).
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.api.strategies import SleeveLockIn, lock_sleeve, unlock_sleeve
from app.modules.strategies.orchestrator import _sleeve_risk_multiplier
from app.modules.strategies.sleeve_allocator import SleeveAllocator


class _Strat:
    sleeve_pct = 0.08  # class default = the DESIGN sleeve

    def __init__(self, sid: str) -> None:
        self.id = sid


class _RecordingAudit:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def record(self, **kw: Any) -> None:
        self.calls.append(kw)


class _FakeEngineState:
    def __init__(self):
        self.data = {}

    async def get(self, key, default=None):
        return self.data.get(key, default)

    async def set(self, key, value):
        self.data[key] = value


def _request(*, slots: dict | None = None):
    orch = SimpleNamespace(slots=slots or {}) if slots is not None else None
    state = SimpleNamespace(
        sleeve_allocator=SleeveAllocator(),
        orchestrator=orch,
        audit_logger=_RecordingAudit(),
        engine_state_repo=_FakeEngineState(),
    )
    return SimpleNamespace(app=SimpleNamespace(state=state))


@pytest.mark.asyncio
async def test_lock_below_design_writes_through_and_shrinks_sizing():
    strat = _Strat("TURN_OF_MONTH")
    req = _request(slots={"TURN_OF_MONTH": SimpleNamespace(strategy=strat)})

    out = await lock_sleeve(
        "TURN_OF_MONTH", SleeveLockIn(sleeve_pct=0.04), req,
    )

    assert out["ok"] is True
    assert out["applied_to_slot"] is True
    assert out["applied_pct"] == 0.04
    assert strat.sleeve_pct == 0.04
    # The lever the sizer actually reads moved: 0.04 / 0.08 = 0.5x.
    assert _sleeve_risk_multiplier(strat) == pytest.approx(0.5)
    # The allocator remembers the pin for the B2 recompute loop.
    alloc = req.app.state.sleeve_allocator
    assert alloc._operator_locks["TURN_OF_MONTH"] == 0.04
    # Audited.
    audit = req.app.state.audit_logger
    assert [c["action"] for c in audit.calls] == ["SLEEVE_LOCKED"]
    assert audit.calls[0]["payload"]["applied_pct"] == 0.04


@pytest.mark.asyncio
async def test_lock_above_design_is_clamped_and_says_so():
    strat = _Strat("ORB_BREAKOUT")
    req = _request(slots={"ORB_BREAKOUT": SimpleNamespace(strategy=strat)})

    out = await lock_sleeve(
        "ORB_BREAKOUT", SleeveLockIn(sleeve_pct=0.50), req,
    )

    assert out["applied_pct"] == pytest.approx(0.08)
    assert "note" in out and "clamped" in out["note"]
    assert strat.sleeve_pct == pytest.approx(0.08)
    # NOT up-sized: multiplier stays exactly 1.0 at design.
    assert _sleeve_risk_multiplier(strat) == pytest.approx(1.0)
    audit = req.app.state.audit_logger
    assert audit.calls[0]["payload"]["clamped"] is True


@pytest.mark.asyncio
async def test_unlock_restores_the_pre_lock_sleeve():
    """P.97 post-ship audit — review [24] made unlock a no-write, but the
    weekly reallocation is CUT-ONLY, so lock-then-unlock was a permanent
    one-way ratchet (and the API note promised a restore that never came).
    Unlock now restores the sleeve recorded at lock time (clamped to
    design); a cut that PRE-DATED the lock is preserved by construction."""
    strat = _Strat("PAIRS_STAT_ARB")
    req = _request(slots={"PAIRS_STAT_ARB": SimpleNamespace(strategy=strat)})
    await lock_sleeve("PAIRS_STAT_ARB", SleeveLockIn(sleeve_pct=0.02), req)
    assert strat.sleeve_pct == 0.02

    out = await unlock_sleeve("PAIRS_STAT_ARB", req)

    alloc = req.app.state.sleeve_allocator
    assert "PAIRS_STAT_ARB" not in alloc._operator_locks
    # Restored to the pre-lock value (the 0.08 design here).
    assert strat.sleeve_pct == pytest.approx(0.08)
    assert out["current_pct"] == pytest.approx(0.08)
    assert out["restored"] is True
    actions = [c["action"] for c in req.app.state.audit_logger.calls]
    assert actions == ["SLEEVE_LOCKED", "SLEEVE_UNLOCKED"]


@pytest.mark.asyncio
async def test_unlock_preserves_a_cut_that_predated_the_lock():
    """The pre-lock value IS the cut value when another controller had
    already cut the sleeve — so unlock restores 0.04, not the 0.08 design."""
    strat = _Strat("PAIRS_STAT_ARB")
    strat.sleeve_pct = 0.04  # a DrawdownThrottle / lifecycle cut
    req = _request(slots={"PAIRS_STAT_ARB": SimpleNamespace(strategy=strat)})
    await lock_sleeve("PAIRS_STAT_ARB", SleeveLockIn(sleeve_pct=0.02), req)
    await unlock_sleeve("PAIRS_STAT_ARB", req)
    assert strat.sleeve_pct == pytest.approx(0.04)


@pytest.mark.asyncio
async def test_unlock_leaves_sleeve_alone_while_a_throttle_tier_is_active():
    strat = _Strat("PAIRS_STAT_ARB")
    req = _request(slots={"PAIRS_STAT_ARB": SimpleNamespace(strategy=strat)})
    await lock_sleeve("PAIRS_STAT_ARB", SleeveLockIn(sleeve_pct=0.02), req)
    req.app.state.engine_state_repo.data["drawdown_throttle_state"] = {
        "active_level": "DRAWDOWN_THROTTLE_50PCT",
    }
    out = await unlock_sleeve("PAIRS_STAT_ARB", req)
    assert strat.sleeve_pct == pytest.approx(0.02)
    assert out["restored"] is False
    assert "throttle" in out["note"]


@pytest.mark.asyncio
async def test_relocking_keeps_the_original_pre_lock_value():
    strat = _Strat("PAIRS_STAT_ARB")
    req = _request(slots={"PAIRS_STAT_ARB": SimpleNamespace(strategy=strat)})
    await lock_sleeve("PAIRS_STAT_ARB", SleeveLockIn(sleeve_pct=0.02), req)
    await lock_sleeve("PAIRS_STAT_ARB", SleeveLockIn(sleeve_pct=0.03), req)
    await unlock_sleeve("PAIRS_STAT_ARB", req)
    assert strat.sleeve_pct == pytest.approx(0.08)


@pytest.mark.asyncio
async def test_lock_for_unregistered_strategy_records_but_flags_it():
    req = _request(slots={})

    out = await lock_sleeve(
        "NOT_REGISTERED", SleeveLockIn(sleeve_pct=0.05), req,
    )

    assert out["ok"] is True
    assert out["applied_to_slot"] is False
    assert out["applied_pct"] is None
    assert "not registered" in out["note"]
    alloc = req.app.state.sleeve_allocator
    assert alloc._operator_locks["NOT_REGISTERED"] == 0.05


@pytest.mark.asyncio
async def test_lock_survives_missing_audit_logger():
    strat = _Strat("IBS_REVERSION")
    req = _request(slots={"IBS_REVERSION": SimpleNamespace(strategy=strat)})
    req.app.state.audit_logger = None

    out = await lock_sleeve(
        "IBS_REVERSION", SleeveLockIn(sleeve_pct=0.04), req,
    )
    assert out["ok"] is True
    assert strat.sleeve_pct == 0.04


@pytest.mark.asyncio
async def test_lock_stores_the_clamped_value_in_the_allocator():
    """P.97 review [31] — an above-design lock stores the CLAMPED value
    in the allocator (not the raw request), so recompute() can't deduct a
    phantom over-budget fraction and the API can't display a sleeve the
    sizer never honored."""
    strat = _Strat("ORB_BREAKOUT")  # design 0.08
    req = _request(slots={"ORB_BREAKOUT": SimpleNamespace(strategy=strat)})
    await lock_sleeve("ORB_BREAKOUT", SleeveLockIn(sleeve_pct=0.50), req)
    alloc = req.app.state.sleeve_allocator
    assert alloc._operator_locks["ORB_BREAKOUT"] == pytest.approx(0.08)


@pytest.mark.asyncio
async def test_lock_persists_to_engine_state():
    """P.97 review [26] — locks persist so a FULL process restart keeps
    them."""
    strat = _Strat("PAIRS_STAT_ARB")
    req = _request(slots={"PAIRS_STAT_ARB": SimpleNamespace(strategy=strat)})
    await lock_sleeve("PAIRS_STAT_ARB", SleeveLockIn(sleeve_pct=0.04), req)
    es = req.app.state.engine_state_repo
    assert es.data["sleeve_operator_locks"]["PAIRS_STAT_ARB"] == pytest.approx(0.04)
    # Unlock clears it from the persisted store too.
    await unlock_sleeve("PAIRS_STAT_ARB", req)
    assert "PAIRS_STAT_ARB" not in es.data["sleeve_operator_locks"]
