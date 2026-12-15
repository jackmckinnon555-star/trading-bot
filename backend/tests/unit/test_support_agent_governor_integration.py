"""P.40 — verify the support_agent feature key is wired into the
LlmCostGovernor's per-feature accounting."""
from __future__ import annotations

from datetime import date


from app.modules.strategies.llm_cost_governor import (
    DEFAULT_FEATURE_CAPS_USD,
    GovernorPolicy,
    LlmCostGovernor,
)


def test_support_agent_in_default_caps():
    assert "support_agent" in DEFAULT_FEATURE_CAPS_USD
    cap = DEFAULT_FEATURE_CAPS_USD["support_agent"]
    assert cap > 0


def test_default_caps_sum_within_global():
    """Per-feature caps should sum to ≤ global $250 (reserve absorbs the slack)."""
    total = sum(DEFAULT_FEATURE_CAPS_USD.values())
    assert total <= 250.0


def test_decide_under_cap_returns_ok():
    g = LlmCostGovernor(GovernorPolicy())
    decision = g.decide(daily_spend={}, feature="support_agent")
    assert decision.action == "OK"


def test_decide_at_feature_cap_disables():
    g = LlmCostGovernor(GovernorPolicy())
    cap = DEFAULT_FEATURE_CAPS_USD["support_agent"]
    # Construct a spend dict where the support_agent bucket has exceeded its
    # cap (per-feature shape: {date: {feature: float}}). The governor counts
    # spend in a rolling 30-day window from `as_of` (defaults to date.today()),
    # so we pin `as_of` to the spend date to keep this test deterministic +
    # time-independent (P.62 — was stale: the hardcoded date fell out of the
    # window once wall-clock moved >30 days past it).
    spend_day = date(2026, 5, 4)
    spend = {spend_day.isoformat(): {"support_agent": cap + 5.0}}
    decision = g.decide(
        daily_spend=spend, feature="support_agent", as_of=spend_day
    )
    assert decision.action == "DISABLE"
