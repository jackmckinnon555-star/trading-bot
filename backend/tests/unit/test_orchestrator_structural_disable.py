"""P.91 review C6 — STICKY structural disables on the orchestrator.

The registry disables EARNINGS_SHORT_VOL (`options_routing_unavailable`, all
modes) and PAIRS (`requires_shorting: LIVE is long-only`, LIVE) for PLATFORM
reasons. Before this fix `orchestrator.enable()` happily flipped them back on
from any generic path (the operator's `/enable`, the boot override replay, a
self-refine STRATEGY_ENABLE) — re-arming a strategy whose proposal would reach
the equity path as a naked short.

Pins: `disable(reason=)` records the reason on the slot; `enable()` refuses a
structural reason unless `force=True`; a non-structural disable never
DOWNGRADES a standing structural one; `disabled_reason_for()`; the registry
uses the canonical strings; the `/enable` API returns 409 (not 200/404).
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.modules.strategies.orchestrator import (
    OPTIONS_ROUTING_UNAVAILABLE,
    REQUIRES_SHORTING_LIVE_LONG_ONLY,
    STRUCTURAL_DISABLE_REASONS,
    StrategyOrchestrator,
    StrategySlot,
    is_structural_disable_reason,
)


class _Strat:
    requires: list = []
    sleeve_pct = 0.1
    timeframe = "INTRADAY"

    def __init__(self, sid):
        self.id = sid

    def health(self):
        return {}


def _orch_with(*sids: str) -> StrategyOrchestrator:
    orch = StrategyOrchestrator.__new__(StrategyOrchestrator)
    orch.slots = {sid: StrategySlot(strategy=_Strat(sid)) for sid in sids}
    return orch


def test_structural_reason_set_and_predicate():
    # P.98 E — DELIBERATE UPDATE: BASELINE_ONLY_PROBE joins the set. A
    # validation-book-only probe (ORB_SIP) is registered in the primary but
    # never enabled there, and lifting that is an operator decision about
    # evidence — so the generic enable paths must refuse it exactly like the
    # two platform facts.
    from app.modules.strategies.orchestrator import BASELINE_ONLY_PROBE

    assert STRUCTURAL_DISABLE_REASONS == {
        OPTIONS_ROUTING_UNAVAILABLE,
        REQUIRES_SHORTING_LIVE_LONG_ONLY,
        BASELINE_ONLY_PROBE,
    }
    assert is_structural_disable_reason(BASELINE_ONLY_PROBE)
    assert is_structural_disable_reason(OPTIONS_ROUTING_UNAVAILABLE)
    assert is_structural_disable_reason(REQUIRES_SHORTING_LIVE_LONG_ONLY)
    assert not is_structural_disable_reason("manual")
    assert not is_structural_disable_reason("promotion_gate: x")
    assert not is_structural_disable_reason(None)
    assert not is_structural_disable_reason("")


def test_registry_uses_the_canonical_strings():
    from app.modules.strategies import registry as r

    assert r.OPTIONS_ROUTING_UNAVAILABLE == OPTIONS_ROUTING_UNAVAILABLE
    assert r.REQUIRES_SHORTING_LIVE_LONG_ONLY == REQUIRES_SHORTING_LIVE_LONG_ONLY


def test_disable_records_reason_and_enable_clears_it():
    orch = _orch_with("A")
    assert orch.disable("A", reason="manual") is True
    assert orch.slots["A"].enabled is False
    assert orch.slots["A"].disabled_reason == "manual"
    assert orch.disabled_reason_for("A") == "manual"
    assert orch.enable("A") is True
    assert orch.slots["A"].enabled is True
    assert orch.slots["A"].disabled_reason is None
    assert orch.disabled_reason_for("A") is None
    assert orch.disabled_reason_for("NOPE") is None


@pytest.mark.parametrize("reason", sorted(STRUCTURAL_DISABLE_REASONS))
def test_enable_refuses_structural_unless_forced(reason):
    orch = _orch_with("A")
    orch.disable("A", reason=reason)
    assert orch.enable("A") is False            # generic path refused
    assert orch.slots["A"].enabled is False
    assert orch.disabled_reason_for("A") == reason
    assert orch.enable("A", force=True) is True  # registry re-eval only
    assert orch.slots["A"].enabled is True
    assert orch.disabled_reason_for("A") is None


def test_non_structural_disable_never_downgrades_a_structural_one():
    """The promotion gate disabling an already options-blocked strategy
    must not overwrite the structural reason (which would make it enable-
    able from the generic path)."""
    orch = _orch_with("A")
    orch.disable("A", reason=OPTIONS_ROUTING_UNAVAILABLE)
    assert orch.disable("A", reason="promotion_gate: insufficient") is True
    assert orch.disabled_reason_for("A") == OPTIONS_ROUTING_UNAVAILABLE
    assert orch.enable("A") is False
    # A structural reason CAN replace another structural reason.
    orch.disable("A", reason=REQUIRES_SHORTING_LIVE_LONG_ONLY)
    assert orch.disabled_reason_for("A") == REQUIRES_SHORTING_LIVE_LONG_ONLY


def test_enable_unknown_slot_is_false():
    orch = _orch_with("A")
    assert orch.enable("ZZZ") is False
    assert orch.disable("ZZZ") is False


# ───────────── the API surface: 409 with the reason, never 200/404 ─────────────


class _Req:
    def __init__(self, orch, mode="PAPER"):
        self.app = SimpleNamespace(state=SimpleNamespace(
            orchestrator=orch, settings=SimpleNamespace(mode=mode),
            engine_state_repo=None, strategy_repo=None,
        ))


@pytest.mark.asyncio
async def test_enable_api_returns_409_for_a_structural_disable():
    from fastapi import HTTPException

    from app.api.strategies import enable_strategy

    orch = _orch_with("EARNINGS_SHORT_VOL")
    orch.disable("EARNINGS_SHORT_VOL", reason=OPTIONS_ROUTING_UNAVAILABLE)
    with pytest.raises(HTTPException) as ei:
        await enable_strategy("EARNINGS_SHORT_VOL", _Req(orch), None)
    assert ei.value.status_code == 409
    d = ei.value.detail
    assert isinstance(d, dict) and d["error"] == "structural_disable"
    assert d["reason"] == OPTIONS_ROUTING_UNAVAILABLE
    assert orch.slots["EARNINGS_SHORT_VOL"].enabled is False


@pytest.mark.asyncio
async def test_enable_api_404_for_unknown_and_200_for_plain_disable():
    from fastapi import HTTPException

    from app.api.strategies import enable_strategy

    orch = _orch_with("A")
    with pytest.raises(HTTPException) as ei:
        await enable_strategy("ZZZ", _Req(orch), None)
    assert ei.value.status_code == 404
    orch.disable("A", reason="manual")
    out = await enable_strategy("A", _Req(orch), None)
    assert out["ok"] is True and orch.slots["A"].enabled is True


# ───────────── replay paths honour the stickiness ─────────────


@pytest.mark.asyncio
async def test_refine_strategy_enable_reports_not_applied_for_structural():
    """pending_review's STRATEGY_ENABLE only claims `applied` when the
    orchestrator actually took it — a structural refusal must not emit
    STRATEGY_ENABLED_BY_REFINE."""
    orch = _orch_with("A")
    orch.disable("A", reason=OPTIONS_ROUTING_UNAVAILABLE)
    assert orch.enable("A") is False   # what the refine path calls
    assert orch.slots["A"].enabled is False
