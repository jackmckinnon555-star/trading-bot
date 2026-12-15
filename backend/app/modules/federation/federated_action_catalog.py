"""Federated-action catalog (P.43 Phase 0).

The federation safety contract: which audit actions are eligible to
be relayed to the team hub, and which must NEVER leave the local
machine. The future hub-relay (`p44-federation-full.md`) gates every
outbound audit row on `is_federated(action)`.

Design rule (from the archived federation spec): operator-facing
*configuration* and *governance* events federate so a team shares
one strategy/agent/learning state; every *trade*, *fill*, *kill*,
and *credential* event is per-user and NEVER federates — User A's
fills, P&L, and broker keys must not leak to User B.

Phase 0 ships the catalog only — no audit-logger call sites change.
The catalog is correct + testable now and becomes the relay gate
when the hub lands.
"""
from __future__ import annotations

# Operator config / governance / agent / learning meta-events. These
# describe the SHARED virtual instance and are safe to federate.
FEDERATED_ACTIONS: frozenset[str] = frozenset({
    "STRATEGY_ENABLED", "STRATEGY_DISABLED",
    "PARAM_TUNED_TIER2", "PARAM_REVERTED_INVALID_STATE",
    "WALK_FORWARD_REVERTED", "WALK_FORWARD_KEPT",
    "STRATEGY_DECAY_FLAG", "STRATEGY_AUTO_DISABLED",
    "SLEEVE_CUT_DECAY", "SLEEVE_CUT_CORRELATION", "SLEEVE_RESTORED",
    "FACTOR_AUTO_MUTED", "FACTOR_AUTO_UNMUTED",
    "LLM_SELF_REFINE_PROPOSAL",
    "HITL_REVIEW_REQUESTED", "HITL_REVIEW_APPROVED", "HITL_REVIEW_REJECTED",
    "FREEZE_WINDOW_DECLARED", "FREEZE_WINDOW_DELETED",
    "FREEZE_WINDOW_EXPIRED",
    "COUNTERFACTUAL_FORK_OPENED", "COUNTERFACTUAL_FORK_COLLAPSED",
    "LEARNING_SNAPSHOT_CAPTURED", "SNAPSHOT_THINNING_RAN",
    "SUPPORT_AGENT_SESSION_STARTED", "SUPPORT_AGENT_SESSION_FINISHED",
    "SUPPORT_AGENT_PATCH_APPLIED", "SUPPORT_AGENT_PATCH_OPERATOR_REVERTED",
    "PEER_JOINED", "PEER_LEFT", "TEAM_SECRET_ROTATED",
    "SYNC_CONFLICT_DETECTED", "SYNC_CONFLICT_RESOLVED",
})

# Per-user execution + money + secret events. Hardcoded refusal —
# these can NEVER be federated regardless of any future config.
NEVER_FEDERATED: frozenset[str] = frozenset({
    "STRATEGY_TRADE_SUBMITTED", "TRADE_FILLED", "TRADE_PARTIAL_FILL",
    "TRADE_REJECTED", "STOP_HIT", "TARGET_HIT", "MAX_HOLD_EXIT",
    "EOD_FORCED_EXIT", "BREAKER_FIRED", "KILL_SWITCH_ENGAGED",
    "WASH_SALE_DETECTED", "INTRADAY_MARGIN_BLOCK",
    "CREDENTIAL_STORED", "CREDENTIAL_DELETED",
    "ANTHROPIC_CLIENT_HOT_SWAPPED",
    "EQUITY_CURVE_SNAPSHOT",
})


def is_federated(action: str) -> bool:
    """True iff `action` is eligible to be relayed to the team hub.

    Conservative by default: an action not explicitly in
    FEDERATED_ACTIONS does NOT federate. NEVER_FEDERATED is an
    explicit, redundant refusal layer — anything in it is barred even
    if a future edit mistakenly also lists it as federated.
    """
    if action in NEVER_FEDERATED:
        return False
    return action in FEDERATED_ACTIONS
