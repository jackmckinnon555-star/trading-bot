"""LlmCostGovernor unit tests (P.17.1)."""
from __future__ import annotations
from datetime import date, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.modules.strategies.llm_cost_governor import (
    GovernorPolicy,
    LlmCostGovernor,
)


# ─────────────────────── pure decision logic ───────────────────────


def test_zero_spend_returns_ok():
    g = LlmCostGovernor()
    decision = g.decide(daily_spend={}, as_of=date(2026, 4, 30))
    assert decision.action == "OK"
    assert decision.cumulative_usd == 0.0


def test_under_warn_threshold_returns_ok():
    g = LlmCostGovernor(GovernorPolicy(budget_usd_per_30d=250.0, warn_at_pct=0.80))
    today = date(2026, 4, 30)
    spend = {(today - timedelta(days=i)).isoformat(): 5.0 for i in range(30)}
    # 30 * $5 = $150 → 60% of budget → OK
    decision = g.decide(daily_spend=spend, as_of=today)
    assert decision.action == "OK"
    assert decision.cumulative_usd == pytest.approx(150.0)


def test_at_warn_threshold_returns_warn():
    g = LlmCostGovernor(GovernorPolicy(budget_usd_per_30d=250.0, warn_at_pct=0.80))
    today = date(2026, 4, 30)
    # 30 * $7 = $210 → 84% → WARN
    spend = {(today - timedelta(days=i)).isoformat(): 7.0 for i in range(30)}
    decision = g.decide(daily_spend=spend, as_of=today)
    assert decision.action == "WARN"
    assert decision.pct_of_budget == pytest.approx(0.84, abs=0.01)


def test_over_budget_returns_disable():
    g = LlmCostGovernor(GovernorPolicy(budget_usd_per_30d=250.0))
    today = date(2026, 4, 30)
    # 30 * $10 = $300 → over → DISABLE
    spend = {(today - timedelta(days=i)).isoformat(): 10.0 for i in range(30)}
    decision = g.decide(daily_spend=spend, as_of=today)
    assert decision.action == "DISABLE"
    assert decision.cumulative_usd == pytest.approx(300.0)
    assert "$300" in (decision.reason or "")


def test_filter_excludes_old_days():
    g = LlmCostGovernor(GovernorPolicy(budget_usd_per_30d=250.0, lookback_days=30))
    today = date(2026, 4, 30)
    spend = {
        # 30 days within window
        **{(today - timedelta(days=i)).isoformat(): 8.0 for i in range(30)},
        # 5 old days outside window
        (today - timedelta(days=45)).isoformat(): 100.0,
        (today - timedelta(days=60)).isoformat(): 100.0,
    }
    decision = g.decide(daily_spend=spend, as_of=today)
    # 30 * 8 = 240 — only window-internal spend counted.
    assert decision.cumulative_usd == pytest.approx(240.0)


def test_filter_excludes_future_dates():
    """Clock skew on a restored snapshot shouldn't allow fake spend reduction."""
    g = LlmCostGovernor()
    today = date(2026, 4, 30)
    spend = {
        today.isoformat(): 50.0,
        (today + timedelta(days=10)).isoformat(): 50.0,  # future — ignored
    }
    decision = g.decide(daily_spend=spend, as_of=today)
    assert decision.cumulative_usd == pytest.approx(50.0)


def test_malformed_keys_skipped():
    g = LlmCostGovernor()
    today = date(2026, 4, 30)
    spend = {
        "not-a-date": 100.0,
        today.isoformat(): 5.0,
        "2026-13-99": 100.0,
    }
    decision = g.decide(daily_spend=spend, as_of=today)
    assert decision.cumulative_usd == pytest.approx(5.0)


def test_malformed_values_skipped():
    g = LlmCostGovernor()
    today = date(2026, 4, 30)
    spend = {
        today.isoformat(): "not a number",
        (today - timedelta(days=1)).isoformat(): 10.0,
    }
    decision = g.decide(daily_spend=spend, as_of=today)
    assert decision.cumulative_usd == pytest.approx(10.0)


# ─────────────────────── enforce side-effects ───────────────────────


@pytest.mark.asyncio
async def test_enforce_ok_does_nothing():
    g = LlmCostGovernor()
    decision = g.decide(daily_spend={})
    orch = MagicMock()
    orch.disable = MagicMock()
    audit = MagicMock(record=AsyncMock())
    sink = MagicMock(strategy_decay_flagged=AsyncMock())
    out = await g.enforce(decision, orchestrator=orch, audit_logger=audit, alert_sink=sink)
    assert out is False
    orch.disable.assert_not_called()
    audit.record.assert_not_called()
    sink.strategy_decay_flagged.assert_not_called()


@pytest.mark.asyncio
async def test_enforce_warn_fires_alert_only():
    g = LlmCostGovernor(GovernorPolicy(budget_usd_per_30d=250.0, warn_at_pct=0.80))
    today = date(2026, 4, 30)
    spend = {(today - timedelta(days=i)).isoformat(): 7.0 for i in range(30)}
    decision = g.decide(daily_spend=spend, as_of=today)
    assert decision.action == "WARN"

    orch = MagicMock()
    orch.disable = MagicMock()
    audit = MagicMock(record=AsyncMock())
    sink = MagicMock(strategy_decay_flagged=AsyncMock())
    out = await g.enforce(decision, orchestrator=orch, audit_logger=audit, alert_sink=sink)
    assert out is False
    sink.strategy_decay_flagged.assert_awaited_once()
    orch.disable.assert_not_called()
    audit.record.assert_not_called()


@pytest.mark.asyncio
async def test_enforce_disable_invokes_orchestrator_audit_alert():
    g = LlmCostGovernor(GovernorPolicy(budget_usd_per_30d=100.0))
    today = date(2026, 4, 30)
    spend = {(today - timedelta(days=i)).isoformat(): 5.0 for i in range(30)}
    decision = g.decide(daily_spend=spend, as_of=today)
    assert decision.action == "DISABLE"

    slot = MagicMock(enabled=True)
    orch = MagicMock(slots={"LLM_EVENT": slot})
    orch.disable = MagicMock(return_value=True)
    audit = MagicMock(record=AsyncMock())
    sink = MagicMock(strategy_decay_flagged=AsyncMock())

    out = await g.enforce(decision, orchestrator=orch, audit_logger=audit, alert_sink=sink)
    assert out is True
    orch.disable.assert_called_once()
    audit.record.assert_awaited_once()
    audit_call = audit.record.await_args
    assert audit_call.kwargs["action"] == "STRATEGY_AUTO_DISABLED"
    sink.strategy_decay_flagged.assert_awaited_once()
    sink_call = sink.strategy_decay_flagged.await_args
    assert sink_call.kwargs["level"] == "AUTO_DISABLE"


@pytest.mark.asyncio
async def test_enforce_idempotent_when_already_disabled():
    g = LlmCostGovernor(GovernorPolicy(budget_usd_per_30d=100.0))
    today = date(2026, 4, 30)
    spend = {(today - timedelta(days=i)).isoformat(): 5.0 for i in range(30)}
    decision = g.decide(daily_spend=spend, as_of=today)

    slot = MagicMock(enabled=False)  # already disabled
    orch = MagicMock(slots={"LLM_EVENT": slot})
    orch.disable = MagicMock()
    audit = MagicMock(record=AsyncMock())
    sink = MagicMock(strategy_decay_flagged=AsyncMock())

    out = await g.enforce(decision, orchestrator=orch, audit_logger=audit, alert_sink=sink)
    assert out is False
    orch.disable.assert_not_called()
    audit.record.assert_not_called()
    sink.strategy_decay_flagged.assert_not_called()


@pytest.mark.asyncio
async def test_enforce_no_slot_returns_false():
    g = LlmCostGovernor(GovernorPolicy(budget_usd_per_30d=100.0))
    today = date(2026, 4, 30)
    spend = {(today - timedelta(days=i)).isoformat(): 5.0 for i in range(30)}
    decision = g.decide(daily_spend=spend, as_of=today)
    orch = MagicMock(slots={})
    out = await g.enforce(decision, orchestrator=orch)
    assert out is False


# ─────────────────────── persistence helpers ───────────────────────


def test_append_daily_spend_overwrites_today():
    g = LlmCostGovernor()
    store: dict = {}
    today = date(2026, 4, 30)
    g.append_daily_spend(store, today=today, usd=5.0)
    g.append_daily_spend(store, today=today, usd=12.0)
    assert store[today.isoformat()] == 12.0


def test_append_negative_ignored():
    g = LlmCostGovernor()
    store: dict = {}
    today = date(2026, 4, 30)
    g.append_daily_spend(store, today=today, usd=-1.0)
    assert today.isoformat() not in store


def test_prune_old_drops_outside_window():
    g = LlmCostGovernor()
    today = date(2026, 4, 30)
    store = {
        today.isoformat(): 5.0,
        (today - timedelta(days=30)).isoformat(): 5.0,
        (today - timedelta(days=90)).isoformat(): 5.0,  # > 60 keep_days
    }
    pruned = g.prune_old(store, today=today, keep_days=60)
    assert today.isoformat() in pruned
    assert (today - timedelta(days=30)).isoformat() in pruned
    assert (today - timedelta(days=90)).isoformat() not in pruned


# ─────────────────────────── P.27.A — per-feature ───────────────────────────


def test_decide_per_feature_returns_feature_scoped_decision():
    g = LlmCostGovernor(
        GovernorPolicy(
            budget_usd_per_30d=250.0,
            feature_caps_usd={"tier_4_critique": 50.0, "daily_report": 5.0},
        )
    )
    today = date(2026, 4, 30)
    store: dict = {
        today.isoformat(): {
            "tier_4_critique": 12.0,
            "daily_report": 1.0,
        }
    }
    out = g.decide(daily_spend=store, as_of=today, feature="tier_4_critique")
    assert out.action == "OK"
    assert out.feature == "tier_4_critique"
    assert out.cumulative_usd == 12.0
    assert out.budget_usd == 50.0
    assert out.global_cumulative_usd == 13.0


def test_decide_per_feature_warn_at_80pct():
    g = LlmCostGovernor(
        GovernorPolicy(
            budget_usd_per_30d=250.0,
            feature_caps_usd={"tier_4_critique": 10.0},
        )
    )
    today = date(2026, 4, 30)
    store = {today.isoformat(): {"tier_4_critique": 8.5}}
    out = g.decide(daily_spend=store, as_of=today, feature="tier_4_critique")
    assert out.action == "WARN"
    assert out.feature == "tier_4_critique"


def test_decide_per_feature_disable_at_cap():
    g = LlmCostGovernor(
        GovernorPolicy(
            budget_usd_per_30d=250.0,
            feature_caps_usd={"tier_4_critique": 10.0},
        )
    )
    today = date(2026, 4, 30)
    store = {today.isoformat(): {"tier_4_critique": 11.0}}
    out = g.decide(daily_spend=store, as_of=today, feature="tier_4_critique")
    assert out.action == "DISABLE"
    assert "tier_4_critique" in (out.reason or "")


def test_decide_per_feature_global_cap_overrides():
    """Even when feature cap is healthy, a maxed-out global cap
    should DISABLE the feature."""
    g = LlmCostGovernor(
        GovernorPolicy(
            budget_usd_per_30d=20.0,  # tiny global cap
            feature_caps_usd={"tier_4_critique": 50.0},  # generous feature cap
        )
    )
    today = date(2026, 4, 30)
    store = {
        today.isoformat(): {
            "tier_4_critique": 5.0,
            "daily_report": 18.0,  # pushes global past 20
        }
    }
    out = g.decide(daily_spend=store, as_of=today, feature="tier_4_critique")
    assert out.action == "DISABLE"
    assert "global" in (out.reason or "").lower()


def test_per_feature_breakdown_returns_caps_and_pct():
    g = LlmCostGovernor(
        GovernorPolicy(
            feature_caps_usd={"tier_4_critique": 50.0, "daily_report": 5.0},
        )
    )
    today = date(2026, 4, 30)
    store = {
        today.isoformat(): {"tier_4_critique": 25.0, "daily_report": 2.5},
    }
    out = g.per_feature_breakdown(daily_spend=store, as_of=today)
    assert out["tier_4_critique"]["spend"] == 25.0
    assert out["tier_4_critique"]["cap"] == 50.0
    assert out["tier_4_critique"]["pct"] == 0.5
    assert out["daily_report"]["pct"] == 0.5


def test_append_daily_spend_per_feature_increments():
    g = LlmCostGovernor()
    today = date(2026, 4, 30)
    store: dict = {}
    g.append_daily_spend(store, today=today, usd=0.05, feature="tier_4_critique")
    g.append_daily_spend(store, today=today, usd=0.05, feature="tier_4_critique")
    g.append_daily_spend(store, today=today, usd=0.20, feature="daily_report")
    assert store[today.isoformat()]["tier_4_critique"] == 0.10
    assert store[today.isoformat()]["daily_report"] == 0.20


def test_append_daily_spend_promotes_legacy_float_to_dict():
    g = LlmCostGovernor()
    today = date(2026, 4, 30)
    store: dict = {today.isoformat(): 0.50}  # legacy flat bucket
    g.append_daily_spend(store, today=today, usd=0.10, feature="tier_4_critique")
    assert isinstance(store[today.isoformat()], dict)
    assert store[today.isoformat()]["tier_4_critique"] == 0.10
    assert store[today.isoformat()]["__legacy__"] == 0.50


def test_decide_handles_mixed_legacy_and_per_feature_buckets():
    """Daily spend dict may have legacy floats AND per-feature dicts
    on different days. The global decision should sum across both."""
    g = LlmCostGovernor()
    today = date(2026, 4, 30)
    store = {
        (today - timedelta(days=5)).isoformat(): 30.0,            # legacy
        today.isoformat(): {"tier_4_critique": 10.0, "daily_report": 2.0},
    }
    out = g.decide(daily_spend=store, as_of=today)
    assert out.cumulative_usd == 42.0
