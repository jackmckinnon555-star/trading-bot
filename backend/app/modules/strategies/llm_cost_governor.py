"""LlmCostGovernor — auto-disable LlmEventStrategy when cumulative LLM
spend exceeds the configured 30-day budget.

Per pivot plan §P.C.7 risk policy:
> Cumulative LLM spend > 0.5% of $50k equity over 30 days ($250) →
> auto-disable LlmEventStrategy via PromotionGate.

This module is the gate. Every nightly run:
  1. Reads daily LLM spend buckets from `engine_state.llm_spend_daily`
     (the strategy persists `cost.snapshot()` here per tick).
  2. Sums the trailing 30 days.
  3. If > `budget_usd` → disable the strategy via the orchestrator AND
     write `STRATEGY_AUTO_DISABLED` to the audit chain AND surface a
     CRITICAL alert through the AlertSink.

The governor is intentionally pure: pass it (orchestrator, audit_logger,
alert_sink, today, daily_spend) and it returns a `GovernorDecision`.
The lifespan wiring below the governor handles persistence + scheduling.

Note: LlmEventStrategy's `LlmCostTracker` is in-memory; without the
persistence wiring (see lifespan), spend resets to zero on every
restart, making the gate fail-open. The wiring records each daily total
into `engine_state` so trailing-30 stays honest across restarts.
"""
from __future__ import annotations

import contextlib
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

import structlog

log = structlog.get_logger("strategy.llm_cost_governor")

# Reasons a budget check refuses because it could not evaluate the budget at
# all, as opposed to a cap that was genuinely reached.
BUDGET_UNAVAILABLE_PREFIXES = ("spend record unreadable", "cost governor error")


def is_budget_unavailable(reason: str | None) -> bool:
    return bool(reason) and str(reason).startswith(BUDGET_UNAVAILABLE_PREFIXES)


async def feature_budget_decision(
    engine_state_repo: Any,
    *,
    feature: str | None = None,
    governor: Any = None,
) -> tuple[Any, str | None, float | None]:
    """One fail-closed budget gate for any LLM caller.

    Returns `(action, reason, cumulative_usd)`. An unreadable spend record, or
    a governor that raises, refuses with a reason naming that cause, so callers
    can tell it apart from a cap that was reached. A missing record (nothing
    spent yet) is an empty spend dict, not a refusal.
    """
    gov = governor if governor is not None else LlmCostGovernor()
    spend: dict[str, Any] = {}
    if engine_state_repo is not None:
        try:
            raw = await engine_state_repo.get("llm_spend_daily")
        except Exception as e:  # noqa: BLE001
            log.warning("llm_budget.spend_read_failed", feature=feature, err=str(e))
            return "DISABLE", f"spend record unreadable ({type(e).__name__})", None
        if isinstance(raw, dict):
            spend = raw
    try:
        if feature is None:
            decision = gov.decide(daily_spend=spend)
        else:
            decision = gov.decide(daily_spend=spend, feature=feature)
    except Exception as e:  # noqa: BLE001
        log.warning("llm_budget.governor_err", feature=feature, err=str(e))
        return "DISABLE", f"cost governor error ({type(e).__name__})", None
    action = getattr(decision, "action", "OK") or "OK"
    spent: float | None
    try:
        raw_spent = getattr(decision, "cumulative_usd", None)
        spent = float(raw_spent) if raw_spent is not None else None
    except (TypeError, ValueError):
        spent = None
    return action, ("spend cap reached" if action == "DISABLE" else None), spent


def budget_check_for(engine_state_repo: Any, *, feature: str, governor: Any = None):
    """An async `() -> bool` that allows a call only when the budget allows it."""

    async def _check() -> bool:
        action, _reason, _spent = await feature_budget_decision(
            engine_state_repo, feature=feature, governor=governor
        )
        return action != "DISABLE"

    return _check


async def record_daily_spend(
    engine_state_repo: Any, *, feature: str, usd: float, today: date
) -> bool:
    """Add one call's spend to `llm_spend_daily`. Returns True when saved.

    A missing record starts empty. A record that can't be read is left
    alone and this call's spend is dropped: writing a fresh dict over it
    would erase the 30-day history every cap reads. A record that reads
    but isn't a dict holds no history; it is copied to
    `llm_spend_daily_corrupt` and counting starts again, because every cap
    reads such a record as zero spend and would otherwise never bind.
    """
    try:
        store = await engine_state_repo.get("llm_spend_daily")
    except Exception as e:  # noqa: BLE001
        log.warning(
            "llm_governor.spend_record_read_err",
            feature=feature,
            usd=usd,
            err=type(e).__name__,
        )
        return False
    if store is None:
        store = {}
    elif not isinstance(store, dict):
        log.error(
            "llm_governor.spend_record_not_a_dict",
            feature=feature,
            usd=usd,
            kind=type(store).__name__,
        )
        try:
            await engine_state_repo.set("llm_spend_daily_corrupt", store)
        except Exception as e:  # noqa: BLE001
            log.warning("llm_governor.spend_record_backup_err", err=type(e).__name__)
            return False
        store = {}
    LlmCostGovernor.append_daily_spend(store, today=today, usd=usd, feature=feature)
    try:
        await engine_state_repo.set("llm_spend_daily", store)
    except Exception as e:  # noqa: BLE001
        log.warning("lifespan.cost_recorder_persist_err", err=str(e))
        return False
    return True


# P.27.A — per-feature LLM cost caps. Total still capped at
# budget_usd_per_30d; each feature has its own sub-cap so a single
# feature's spike can't starve the others. The sum of per-feature
# caps may exceed the global cap (slack / reserve); the global cap
# always wins.
DEFAULT_FEATURE_CAPS_USD: dict[str, float] = {
    "tier_4_critique": 50.0,
    "tier_4_self_eval": 20.0,
    "tier_4_request_backtest": 30.0,
    "daily_report": 5.0,
    "operator_force_review": 25.0,
    # P.101 — $5 carved out for the two operator-triggered explainers below
    # (why_pnl had NO cap and was never checked; journal_review is new).
    "llm_event_strategy": 75.0,
    # P.40 — in-app support agent (DIAGNOSE / PROPOSE_PATCH / PROPOSE_FEATURE).
    # Re-budgeted from the existing reserve: $30 carved out, $10 left.
    "support_agent": 30.0,
    # P.41.H — BASELINE weekly report Anthropic narrative ($5/30d, cached
    # ~$0.05/week, so plenty of headroom). Re-budgeted from reserve.
    "baseline_report": 5.0,
    # P.101 — per-trade "why it made/lost money" paragraph + the journal
    # review's optional narrative. Both are button/cached, both keyless-safe.
    "why_pnl": 3.0,
    "journal_review": 2.0,
    "reserve": 5.0,
}


@dataclass(slots=True, frozen=True)
class GovernorPolicy:
    budget_usd_per_30d: float = 250.0
    warn_at_pct: float = 0.80          # warn at 80% of budget
    disable_strategy_id: str = "LLM_EVENT"
    lookback_days: int = 30
    # P.27.A — per-feature caps. Empty dict ⇒ legacy single-budget mode.
    feature_caps_usd: dict[str, float] = field(
        default_factory=lambda: dict(DEFAULT_FEATURE_CAPS_USD)
    )


@dataclass(slots=True)
class GovernorDecision:
    cumulative_usd: float
    budget_usd: float
    pct_of_budget: float
    action: str                         # "OK" | "WARN" | "DISABLE"
    reason: str | None = None
    # P.27.A — when present, this decision was scoped to a single
    # feature. The bare `cumulative_usd` is THAT feature's spend; the
    # `global_cumulative_usd` is the total across all features.
    feature: str | None = None
    global_cumulative_usd: float | None = None


class LlmCostGovernor:
    """Stateless calculator + side-effect coordinator. Construct once,
    call `evaluate(...)` on the daily cron + on every strategy tick (cheap
    when the spend dict is already in memory)."""

    def __init__(self, policy: GovernorPolicy | None = None) -> None:
        self.policy = policy or GovernorPolicy()

    # ─────────────────────── pure decision ───────────────────────

    def decide(
        self,
        *,
        daily_spend: dict[str, Any],   # {YYYY-MM-DD: usd | {feature: usd}}
        as_of: date | None = None,
        feature: str | None = None,
    ) -> GovernorDecision:
        """Compute trailing-N-day cumulative spend and surface the action.

        `daily_spend` accepts either:
          - LEGACY: `{YYYY-MM-DD: float}` — flat per-day spend.
          - P.27.A: `{YYYY-MM-DD: {feature: float}}` — per-feature
            sub-buckets per day.

        When `feature` is passed, the decision is scoped to that
        feature's per-feature cap (from `policy.feature_caps_usd`) AND
        cross-checked against the global cap. The whichever-is-tighter
        decision is returned.
        """
        today = as_of or date.today()
        floor_date = today - timedelta(days=self.policy.lookback_days - 1)

        # Compute totals: per-feature dict + global sum.
        per_feature_total: dict[str, float] = {}
        global_cumulative = 0.0
        for k, v in (daily_spend or {}).items():
            try:
                d = date.fromisoformat(k)
            except (TypeError, ValueError):
                continue
            if d < floor_date or d > today:
                continue
            if isinstance(v, dict):
                for feat, usd in v.items():
                    try:
                        usd_f = float(usd)
                    except (TypeError, ValueError):
                        continue
                    per_feature_total[feat] = per_feature_total.get(feat, 0.0) + usd_f
                    global_cumulative += usd_f
            else:
                try:
                    usd_f = float(v)
                except (TypeError, ValueError):
                    continue
                # legacy bucket → counts toward global only
                global_cumulative += usd_f
        global_cumulative = round(global_cumulative, 4)
        global_budget = self.policy.budget_usd_per_30d

        # Per-feature scoped decision.
        if feature is not None:
            feature_cap = self.policy.feature_caps_usd.get(feature, 0.0)
            feature_spend = round(per_feature_total.get(feature, 0.0), 4)
            # If the feature isn't in the cap dict, we treat it as
            # uncapped at feature level — only the global cap binds.
            feature_pct = (
                feature_spend / feature_cap if feature_cap > 0 else 0.0
            )
            global_pct = (
                global_cumulative / global_budget if global_budget > 0 else 0.0
            )
            # Take the tighter constraint.
            if global_cumulative >= global_budget:
                return GovernorDecision(
                    cumulative_usd=feature_spend,
                    budget_usd=feature_cap or global_budget,
                    pct_of_budget=round(global_pct, 4),
                    action="DISABLE",
                    reason=(
                        f"global LLM spend ${global_cumulative:.2f} "
                        f">= ${global_budget:.2f} cap"
                    ),
                    feature=feature,
                    global_cumulative_usd=global_cumulative,
                )
            if feature_cap > 0 and feature_spend >= feature_cap:
                return GovernorDecision(
                    cumulative_usd=feature_spend,
                    budget_usd=feature_cap,
                    pct_of_budget=round(feature_pct, 4),
                    action="DISABLE",
                    reason=(
                        f"feature {feature!r} spend ${feature_spend:.2f} "
                        f">= ${feature_cap:.2f} cap"
                    ),
                    feature=feature,
                    global_cumulative_usd=global_cumulative,
                )
            if (
                feature_cap > 0 and feature_pct >= self.policy.warn_at_pct
            ) or global_pct >= self.policy.warn_at_pct:
                return GovernorDecision(
                    cumulative_usd=feature_spend,
                    budget_usd=feature_cap or global_budget,
                    pct_of_budget=round(max(feature_pct, global_pct), 4),
                    action="WARN",
                    reason=(
                        f"feature {feature!r} spend at {feature_pct:.0%}; "
                        f"global at {global_pct:.0%}"
                    ),
                    feature=feature,
                    global_cumulative_usd=global_cumulative,
                )
            return GovernorDecision(
                cumulative_usd=feature_spend,
                budget_usd=feature_cap or global_budget,
                pct_of_budget=round(max(feature_pct, global_pct), 4),
                action="OK",
                reason=None,
                feature=feature,
                global_cumulative_usd=global_cumulative,
            )

        # Global decision (legacy + default path).
        cumulative = global_cumulative
        budget = global_budget
        pct = cumulative / budget if budget > 0 else 0.0

        if cumulative >= budget:
            return GovernorDecision(
                cumulative_usd=cumulative,
                budget_usd=budget,
                pct_of_budget=round(pct, 4),
                action="DISABLE",
                reason=(
                    f"cumulative LLM spend ${cumulative:.2f} "
                    f">= ${budget:.2f} cap over {self.policy.lookback_days}d"
                ),
            )
        if pct >= self.policy.warn_at_pct:
            return GovernorDecision(
                cumulative_usd=cumulative,
                budget_usd=budget,
                pct_of_budget=round(pct, 4),
                action="WARN",
                reason=(
                    f"cumulative LLM spend ${cumulative:.2f} "
                    f"is {pct:.0%} of ${budget:.2f} cap"
                ),
            )
        return GovernorDecision(
            cumulative_usd=cumulative,
            budget_usd=budget,
            pct_of_budget=round(pct, 4),
            action="OK",
            reason=None,
        )

    def per_feature_breakdown(
        self,
        *,
        daily_spend: dict[str, Any],
        as_of: date | None = None,
    ) -> dict[str, dict[str, float]]:
        """Return per-feature trailing-N-day totals + caps for UI use.

        Output: `{feature: {spend, cap, pct}}`. Includes every feature
        in the configured caps + any features observed in the spend
        dict (so an undeclared feature still surfaces).
        """
        today = as_of or date.today()
        floor_date = today - timedelta(days=self.policy.lookback_days - 1)
        spend: dict[str, float] = {}
        for k, v in (daily_spend or {}).items():
            try:
                d = date.fromisoformat(k)
            except (TypeError, ValueError):
                continue
            if d < floor_date or d > today:
                continue
            if isinstance(v, dict):
                for feat, usd in v.items():
                    try:
                        spend[feat] = spend.get(feat, 0.0) + float(usd)
                    except (TypeError, ValueError):
                        continue
        out: dict[str, dict[str, float]] = {}
        seen: set[str] = set(self.policy.feature_caps_usd.keys()) | set(spend.keys())
        for feat in sorted(seen):
            cap = float(self.policy.feature_caps_usd.get(feat, 0.0))
            sp = round(float(spend.get(feat, 0.0)), 4)
            pct = sp / cap if cap > 0 else 0.0
            out[feat] = {"spend": sp, "cap": cap, "pct": round(pct, 4)}
        return out

    # ─────────────────────── enforce ───────────────────────

    async def enforce(
        self,
        decision: GovernorDecision,
        *,
        orchestrator: Any,
        audit_logger: Any | None = None,
        alert_sink: Any | None = None,
    ) -> bool:
        """Apply `decision.action` side-effects.

        Returns True when the strategy was disabled (idempotent — if it's
        already disabled we don't re-fire alerts).
        """
        if decision.action == "OK":
            return False

        if decision.action == "WARN" and alert_sink is not None:
            with contextlib.suppress(Exception):
                await alert_sink.strategy_decay_flagged(
                    strategy_id=self.policy.disable_strategy_id,
                    level="WATCH",
                    reasons=[decision.reason or "LLM spend approaching cap"],
                )
            return False

        # DISABLE
        slot = (
            orchestrator.slots.get(self.policy.disable_strategy_id)
            if orchestrator is not None and hasattr(orchestrator, "slots")
            else None
        )
        if slot is None:
            log.debug(
                "llm_cost_governor.no_slot",
                strategy_id=self.policy.disable_strategy_id,
            )
            return False
        if not slot.enabled:
            # Already disabled — don't re-fire alerts.
            return False

        ok = orchestrator.disable(
            self.policy.disable_strategy_id,
            reason=f"llm_cost_governor: {decision.reason}",
        )
        if not ok:
            return False

        if audit_logger is not None:
            with contextlib.suppress(Exception):
                await audit_logger.record(
                    action="STRATEGY_AUTO_DISABLED",
                    user="system",
                    payload={
                        "strategy_id": self.policy.disable_strategy_id,
                        "reason": decision.reason,
                        "cumulative_usd": decision.cumulative_usd,
                        "budget_usd": decision.budget_usd,
                    },
                )

        if alert_sink is not None:
            with contextlib.suppress(Exception):
                await alert_sink.strategy_decay_flagged(
                    strategy_id=self.policy.disable_strategy_id,
                    level="AUTO_DISABLE",
                    reasons=[decision.reason or "LLM spend cap exceeded"],
                )

        log.warning(
            "llm_cost_governor.auto_disabled",
            strategy_id=self.policy.disable_strategy_id,
            cumulative_usd=decision.cumulative_usd,
            budget_usd=decision.budget_usd,
        )
        return True

    # ─────────────────────── persistence helpers ───────────────────────

    @staticmethod
    def append_daily_spend(
        store: dict[str, Any],
        *,
        today: date,
        usd: float,
        feature: str | None = None,
    ) -> dict[str, Any]:
        """Update the daily spend dict in place; return it for chaining.

        Two modes:
          * Legacy (`feature=None`): `store[today]` is a flat float
            overwrite. Callers MUST pass cumulative spend for today.
          * P.27.A (`feature=<str>`): `store[today]` is a dict of
            `{feature: usd}` and the call ADDS `usd` to the per-feature
            bucket (NOT overwrite — small per-call increments are the
            natural unit when AnthropicClient bills per response).

        Mixed mode is supported (some days flat, some dict) — callers
        of `decide()` handle both.
        """
        if usd < 0:
            return store
        key = today.isoformat()
        if feature is None:
            store[key] = round(float(usd), 4)
            return store
        existing = store.get(key)
        if not isinstance(existing, dict):
            # Promote a legacy float bucket into a dict; preserve the
            # legacy value as `__legacy__` so we don't lose history.
            existing_dict: dict[str, float] = {}
            if isinstance(existing, (int, float)) and existing:
                existing_dict["__legacy__"] = float(existing)
            existing = existing_dict
            store[key] = existing
        existing[feature] = round(
            float(existing.get(feature, 0.0)) + float(usd), 4
        )
        return store

    @staticmethod
    def prune_old(
        store: dict[str, Any], *, today: date, keep_days: int = 60
    ) -> dict[str, Any]:
        """Drop entries older than `keep_days` so the dict doesn't grow
        unbounded. Default 60d gives a 30-day rolling window plus 30 days
        of historical context. Handles both legacy float buckets and
        P.27.A per-feature dict buckets."""
        floor = today - timedelta(days=keep_days)
        out: dict[str, Any] = {}
        for k, v in store.items():
            try:
                d = date.fromisoformat(k)
            except (TypeError, ValueError):
                continue
            if d >= floor:
                out[k] = v
        return out
