"""P.43 Phase 0 — federated-action catalog tests.

The catalog is the federation SAFETY CONTRACT: per-user execution +
money + credential events must never be relayed to a team hub. These
tests lock that contract.
"""
from __future__ import annotations

from app.modules.federation.federated_action_catalog import (
    FEDERATED_ACTIONS,
    NEVER_FEDERATED,
    is_federated,
)


def test_federated_and_never_federated_are_disjoint():
    """An action cannot be both federated and never-federated."""
    overlap = FEDERATED_ACTIONS & NEVER_FEDERATED
    assert overlap == frozenset(), f"actions in both sets: {overlap}"


def test_trade_and_money_actions_are_never_federated():
    """Every execution / money / credential event must be in
    NEVER_FEDERATED — this is the leak-prevention guarantee."""
    must_never_leak = {
        "STRATEGY_TRADE_SUBMITTED", "TRADE_FILLED", "TRADE_PARTIAL_FILL",
        "TRADE_REJECTED", "STOP_HIT", "TARGET_HIT", "MAX_HOLD_EXIT",
        "EOD_FORCED_EXIT", "KILL_SWITCH_ENGAGED",
        "CREDENTIAL_STORED", "CREDENTIAL_DELETED",
        "EQUITY_CURVE_SNAPSHOT",
    }
    for action in must_never_leak:
        assert action in NEVER_FEDERATED, f"{action} must be NEVER_FEDERATED"
        assert is_federated(action) is False


def test_config_actions_are_federated():
    """Operator config / governance events federate so a team shares
    one strategy + agent state."""
    for action in (
        "STRATEGY_ENABLED", "STRATEGY_DISABLED", "PARAM_TUNED_TIER2",
        "FREEZE_WINDOW_DECLARED", "SUPPORT_AGENT_PATCH_APPLIED",
        "HITL_REVIEW_APPROVED",
    ):
        assert action in FEDERATED_ACTIONS
        assert is_federated(action) is True


def test_unknown_action_does_not_federate():
    """is_federated is conservative — an action in neither set does
    NOT federate (default-deny)."""
    assert is_federated("SOME_BRAND_NEW_UNCLASSIFIED_ACTION") is False
    assert is_federated("") is False


def test_never_federated_wins_even_if_also_listed_federated(monkeypatch):
    """Redundant-refusal layer: if a future edit mistakenly adds an
    action to BOTH sets, is_federated still returns False."""
    import app.modules.federation.federated_action_catalog as cat

    monkeypatch.setattr(
        cat, "FEDERATED_ACTIONS", cat.FEDERATED_ACTIONS | {"KILL_SWITCH_ENGAGED"}
    )
    # KILL_SWITCH_ENGAGED is in NEVER_FEDERATED — refusal must win.
    assert cat.is_federated("KILL_SWITCH_ENGAGED") is False
