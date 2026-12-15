"""Self-refine analyzer — Tier 4 of the four-tier learning architecture (P.26).

Runs every 6 hours during RTH. Pulls recent trade aggregates + decay
decisions, asks Claude for a critique via the strict-JSON schema in
`refine_schema`, and emits each parsed proposal as a row in
`pending_review` with `proposal_type ∈ {PARAM_ADJUSTMENT,
STRATEGY_DISABLE, STRATEGY_ENABLE}`. Operator approves via the
existing pending-review UI.

Design rules:

  * Token spend is gated by `LlmCostGovernor.decide()`. WARN halves
    cadence; DISABLE skips the run. The analyzer logs the gate
    decision via `LLM_SELF_REFINE_DISABLED_BY_GOVERNOR` /
    `LLM_SELF_REFINE_THROTTLED` audit rows.
  * Every Claude call emits at most ONE
    `LLM_SELF_REFINE_PROPOSAL` audit row carrying the full parsed
    response. Individual proposals also write
    `LLM_SELF_REFINE_PROPOSAL_QUEUED` when they land in pending_review.
  * Malformed Claude output is dropped (logged as
    `LLM_SELF_REFINE_PARSE_ERROR`); we never trust un-typed JSON.
  * Tests inject a fake Anthropic client; there is no dry-run mode in the
    real client (an earlier note here named an `ANTHROPIC_DRY_RUN` env var
    that never existed).
  * The analyzer is read-mostly: it doesn't apply any change itself.
    Apply happens when the operator approves via the decide endpoint
    (which P.26 also extends to handle non-trade rows).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import structlog
from pydantic import ValidationError

from app.modules.strategies.llm.refine_history import (
    RefineEntry,
    RefineHistory,
)
from app.modules.strategies.llm.refine_prompts import (
    SYSTEM_PROMPT,
    build_user_prompt,
)
from app.modules.strategies.llm.refine_schema import (
    AdjustParamProposal,
    DisableStrategyProposal,
    EnableStrategyProposal,
    NoActionProposal,
    Proposal,
    RefineResponse,
    RequestBacktestProposal,
)

log = structlog.get_logger("strategies.self_refine")

from app.modules.strategies.llm_cost_governor import (  # noqa: E402
    feature_budget_decision,
    is_budget_unavailable,
)


_PROPOSAL_WINDOW_SECONDS = 24 * 3600  # operator has 24h to decide

# Marks "no retry pending" for run_refine_cycle (a focus can itself be None).
NO_REFINE_RETRY: Any = object()


async def run_refine_cycle(dispatcher, analyzer, *, retry: Any = NO_REFINE_RETRY):
    """One self-refine cycle: `(summary, retry)`.

    A run skipped because the budget couldn't be read returns its focus as
    `retry`; passing it back runs the same focus again instead of advancing
    the dispatcher's rotation, which each tick() saves.
    """
    if retry is NO_REFINE_RETRY:
        focus = (await dispatcher.tick()).focus_strategy
    else:
        focus = retry
    summary = await analyzer.run_once(focus_strategy=focus)
    if getattr(summary, "budget_unavailable", False):
        return summary, focus
    return summary, NO_REFINE_RETRY


@dataclass(slots=True)
class AnalyzerSummary:
    proposals_emitted: int = 0
    proposals_skipped: int = 0
    governor_action: str = "OK"
    response_summary: str | None = None
    parse_error: str | None = None
    queued_review_ids: list[int] = field(default_factory=list)
    # P.27.D — multi-step reasoning path. When Claude returns a
    # `REQUEST_BACKTEST` proposal, the analyzer runs Tier 5 inline +
    # records the result here. The next critique sees it via history.
    backtest_results: list[dict[str, Any]] = field(default_factory=list)
    focus_strategy: str | None = None
    history_used: int = 0
    # Why the budget gate refused, and whether it refused because the budget
    # could not be read (the caller retries soon instead of waiting 6 hours).
    governor_reason: str | None = None
    budget_unavailable: bool = False


_PROPOSAL_TYPE_FOR_KIND = {
    "ADJUST_PARAM": "PARAM_ADJUSTMENT",
    "DISABLE_STRATEGY": "STRATEGY_DISABLE",
    "ENABLE_STRATEGY": "STRATEGY_ENABLE",
}


def parse_response(raw: str) -> RefineResponse | None:
    """Strict-pydantic parse. Tolerates leading/trailing whitespace and
    a single fenced ```json block. Returns None on any failure (caller
    logs)."""
    txt = (raw or "").strip()
    if txt.startswith("```"):
        # Strip markdown fence.
        first_nl = txt.find("\n")
        last_fence = txt.rfind("```")
        if first_nl > 0 and last_fence > first_nl:
            txt = txt[first_nl + 1 : last_fence].strip()
    try:
        loaded = json.loads(txt)
    except json.JSONDecodeError:
        return None
    try:
        return RefineResponse.model_validate(loaded)
    except ValidationError:
        return None


def proposal_to_pending_payload(p: Proposal) -> dict[str, Any]:
    """Translate a typed Proposal into the kwargs dict for
    `PendingReviewRepo.create()`. Non-trade rows synthesise placeholder
    side='BUY' + symbol='*' to satisfy the existing CHECK constraint;
    consumers gate on `proposal_type` instead of these fields."""
    if isinstance(p, AdjustParamProposal):
        return {
            "strategy_id": p.strategy_id,
            "symbol": "*",
            "side": "BUY",
            "proposal_json": {
                "kind": p.kind,
                "param": p.param,
                "from_value": p.from_value,
                "to_value": p.to_value,
            },
            "rationale": p.reason,
            "confidence": p.confidence,
            "extra_json": {
                "proposal_type": "PARAM_ADJUSTMENT",
                "param": p.param,
                "from_value": p.from_value,
                "to_value": p.to_value,
                "tier": "TIER_4",
            },
        }
    if isinstance(p, DisableStrategyProposal):
        return {
            "strategy_id": p.strategy_id,
            "symbol": "*",
            "side": "BUY",
            "proposal_json": {"kind": p.kind},
            "rationale": p.reason,
            "confidence": p.confidence,
            "extra_json": {
                "proposal_type": "STRATEGY_DISABLE",
                "tier": "TIER_4",
            },
        }
    if isinstance(p, EnableStrategyProposal):
        return {
            "strategy_id": p.strategy_id,
            "symbol": "*",
            "side": "BUY",
            "proposal_json": {"kind": p.kind},
            "rationale": p.reason,
            "confidence": p.confidence,
            "extra_json": {
                "proposal_type": "STRATEGY_ENABLE",
                "tier": "TIER_4",
            },
        }
    raise ValueError(f"unknown proposal kind: {type(p).__name__}")


class SelfRefineAnalyzer:
    """Stateful coordinator for the periodic Tier-4 critique."""

    def __init__(
        self,
        *,
        anthropic,
        trades_repo,
        pending_review_repo,
        engine_state_repo,
        audit_logger=None,
        cost_governor=None,
        track_record_repo=None,
        tenant_id: str = "default",
        # P.27.D — Tier 5 validator for REQUEST_BACKTEST inline runs.
        validator=None,
        # P.27.D — RefineHistory for conversational memory.
        history: RefineHistory | None = None,
    ):
        self.anthropic = anthropic
        self.trades_repo = trades_repo
        self.pending_review_repo = pending_review_repo
        self.engine_state_repo = engine_state_repo
        self.audit_logger = audit_logger
        self.cost_governor = cost_governor
        self.track_record_repo = track_record_repo
        self.tenant_id = tenant_id
        self.validator = validator
        self.history = history or (
            RefineHistory(engine_state_repo=engine_state_repo)
            if engine_state_repo is not None
            else None
        )

    async def _governor_decision(self) -> tuple[str, str | None]:
        # An unreadable spend record, or a governor that can't decide, skips
        # the run with a reason naming that cause. Both used to count as zero
        # spend and go ahead.
        if self.cost_governor is None:
            return "OK", None
        # Tier-4 calls are billed under `tier_4_critique`; checking only the
        # $250 total left its own $50 cap unenforced. The total still binds.
        action, reason, _spent = await feature_budget_decision(
            self.engine_state_repo,
            feature="tier_4_critique",
            governor=self.cost_governor,
        )
        return action, reason

    async def _governor_action(self) -> str:
        return (await self._governor_decision())[0]

    async def _audit(self, action: str, payload: dict[str, Any]) -> None:
        if self.audit_logger is None:
            return
        try:
            await self.audit_logger.record(
                action=action, user="self_refine", payload=payload
            )
        except Exception as e:
            log.warning("self_refine.audit_err", err=str(e))

    async def _build_inputs(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Pull last-30-day per-strategy aggregates + decay decisions
        from the existing repos. Falls back to empty lists when repos
        aren't wired (so dev / unit tests still drive the path).
        """
        aggregates: list[dict[str, Any]] = []
        decay_decisions: list[dict[str, Any]] = []
        if self.track_record_repo is None:
            return aggregates, decay_decisions
        try:
            rows = await self.track_record_repo.list_recent(limit=20)
        except Exception:
            return aggregates, decay_decisions
        for row in rows:
            sid = getattr(row, "strategy_id", None)
            if sid is None:
                continue
            aggregates.append({
                "strategy_id": sid,
                "n_trades": getattr(row, "n_trades_30d", None),
                "realized_pnl": getattr(row, "realized_pnl_30d", None),
                "expected_edge_total": getattr(row, "expected_edge_30d", None),
                "cost_drag_bps_avg": getattr(row, "cost_drag_bps_avg", None),
                "win_rate": getattr(row, "win_rate_30d", None),
                "avg_win": getattr(row, "avg_win_30d", None),
                "avg_loss": getattr(row, "avg_loss_30d", None),
                "max_drawdown": getattr(row, "max_dd_30d", None),
            })
            decay_decisions.append({
                "strategy_id": sid,
                "level": getattr(row, "decay_level", "OK"),
                "realized_sharpe_30": getattr(row, "realized_sharpe_30", None),
                "realized_sharpe_100": getattr(row, "realized_sharpe_100", None),
                "backtest_sharpe": getattr(row, "backtest_sharpe", None),
            })
        return aggregates, decay_decisions

    async def run_once(
        self,
        *,
        period_label: str = "last 30 days",
        focus_strategy: str | None = None,
    ) -> AnalyzerSummary:
        summary = AnalyzerSummary()
        summary.focus_strategy = focus_strategy

        # Governor gate.
        action, reason = await self._governor_decision()
        summary.governor_action = action
        summary.governor_reason = reason
        if action == "DISABLE":
            unavailable = is_budget_unavailable(reason)
            summary.budget_unavailable = unavailable
            # An unreadable record retries every 10 minutes; one audit row
            # per streak, not one per retry.
            repeat = unavailable and getattr(self, "_unavailable_streak", False)
            self._unavailable_streak = unavailable
            if not repeat:
                await self._audit(
                    "LLM_SELF_REFINE_SKIPPED_BUDGET_UNAVAILABLE"
                    if unavailable
                    else "LLM_SELF_REFINE_DISABLED_BY_GOVERNOR",
                    {"reason": reason or "spend cap reached"},
                )
            return summary
        self._unavailable_streak = False
        if action == "WARN":
            # WARN halves cadence — the lifespan scheduler is
            # responsible for that. The analyzer still runs once but
            # records the throttle for visibility.
            await self._audit(
                "LLM_SELF_REFINE_THROTTLED",
                {"reason": "spend warning, cadence halved"},
            )

        aggregates, decay_decisions = await self._build_inputs()

        # P.27.D — pre-render conversational memory.
        history_block = ""
        if self.history is not None:
            try:
                history_block = await self.history.render_for_prompt(k=8)
                summary.history_used = (
                    history_block.count('"ts":') if history_block else 0
                )
            except Exception:
                history_block = ""

        user_prompt = build_user_prompt(
            period_label=period_label,
            strategy_aggregates=aggregates,
            decay_decisions=decay_decisions,
            history_block=history_block,
            focus_strategy=focus_strategy,
        )

        try:
            raw = await self._call_anthropic(
                system_prompt=SYSTEM_PROMPT, user_prompt=user_prompt
            )
        except Exception as e:
            log.error("self_refine.anthropic_err", err=str(e))
            summary.parse_error = f"anthropic call failed: {e}"
            await self._audit(
                "LLM_SELF_REFINE_PARSE_ERROR",
                {"reason": summary.parse_error},
            )
            return summary

        parsed = parse_response(raw)
        if parsed is None:
            preview = (raw or "")[:500]
            summary.parse_error = "schema validation failed"
            await self._audit(
                "LLM_SELF_REFINE_PARSE_ERROR",
                {"raw_preview": preview},
            )
            return summary

        summary.response_summary = parsed.summary
        await self._audit(
            "LLM_SELF_REFINE_PROPOSAL",
            {
                "summary": parsed.summary,
                "n_proposals": len(parsed.proposals),
                "proposal_kinds": [p.kind for p in parsed.proposals],
                "focus_strategy": focus_strategy,
                "history_entries": summary.history_used,
            },
        )

        # Persist last-run blob for the dashboard pill.
        if self.engine_state_repo is not None:
            try:
                await self.engine_state_repo.set(
                    "self_refine_last_run",
                    {
                        "ts": datetime.now(UTC).isoformat(),
                        "summary": parsed.summary,
                        "n_proposals": len(parsed.proposals),
                        "kinds": [p.kind for p in parsed.proposals],
                        "focus_strategy": focus_strategy,
                    },
                )
            except Exception as e:
                log.warning("self_refine.persist_err", err=str(e))

        # Queue each proposal via pending_review.
        for proposal in parsed.proposals:
            if isinstance(proposal, NoActionProposal):
                summary.proposals_skipped += 1
                continue
            # P.27.D — REQUEST_BACKTEST runs Tier 5 inline + records the
            # result in history. Doesn't go to HITL.
            if isinstance(proposal, RequestBacktestProposal):
                bt_result = await self._handle_request_backtest(proposal)
                if bt_result is not None:
                    summary.backtest_results.append(bt_result)
                summary.proposals_skipped += 1
                continue
            try:
                kwargs = proposal_to_pending_payload(proposal)
            except ValueError as e:
                log.warning("self_refine.unknown_kind", err=str(e))
                summary.proposals_skipped += 1
                continue
            try:
                review_id = await self.pending_review_repo.create(
                    tenant_id=self.tenant_id,
                    window_seconds=_PROPOSAL_WINDOW_SECONDS,
                    **kwargs,
                )
            except Exception as e:
                log.error(
                    "self_refine.queue_err",
                    err=str(e),
                    proposal=getattr(proposal, "kind", None),
                )
                summary.proposals_skipped += 1
                continue
            # Stamp proposal_type on the row. The base create() takes
            # default=TRADE; we update via a small helper if available,
            # else rely on the repo.create_param_adjustment helper if
            # added by the caller.
            await self._stamp_proposal_type(
                review_id, kwargs["extra_json"]["proposal_type"]
            )
            summary.proposals_emitted += 1
            summary.queued_review_ids.append(review_id)
            await self._audit(
                "LLM_SELF_REFINE_PROPOSAL_QUEUED",
                {
                    "review_id": review_id,
                    "proposal_type": kwargs["extra_json"]["proposal_type"],
                    "strategy_id": kwargs["strategy_id"],
                    "rationale": kwargs.get("rationale", "")[:200],
                },
            )

        # P.27.D — append this critique to the conversational history.
        if self.history is not None:
            try:
                await self.history.append(
                    RefineEntry(
                        ts=datetime.now(UTC).isoformat(),
                        summary=parsed.summary,
                        n_proposals=len(parsed.proposals),
                        kinds=[p.kind for p in parsed.proposals],
                        queued_review_ids=list(summary.queued_review_ids),
                        governor_action=summary.governor_action,
                    )
                )
            except Exception as e:
                log.warning("self_refine.history_append_err", err=str(e))

        return summary

    async def _call_anthropic(
        self, *, system_prompt: str, user_prompt: str
    ) -> str | None:
        """Anthropic call wrapper that passes the per-feature `feature`
        kwarg so `LlmCostGovernor` per-feature accounting tracks Tier-4
        spend separately (P.27.A)."""
        # Try the new feature-aware signature first; fall back to the
        # legacy signature for older clients / test mocks.
        try:
            return await self.anthropic.synthesize(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                feature="tier_4_critique",
            )
        except TypeError:
            return await self.anthropic.synthesize(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
            )

    async def _handle_request_backtest(
        self, proposal: RequestBacktestProposal
    ) -> dict[str, Any] | None:
        """Tier 5 inline run for a Tier-4 REQUEST_BACKTEST. Persists
        the result via audit + history so the next critique sees it.
        """
        if self.validator is None:
            await self._audit(
                "LLM_SELF_REFINE_BACKTEST_SKIPPED",
                {
                    "strategy_id": proposal.strategy_id,
                    "param": proposal.param,
                    "reason": "no validator wired",
                },
            )
            return None

        # Look up the current value from engine_state's tuned params,
        # falling back to the param's hard-coded default.
        from app.modules.strategies.learning_bounds import lookup_param

        spec = lookup_param(proposal.strategy_id, proposal.param)
        if spec is None:
            await self._audit(
                "LLM_SELF_REFINE_BACKTEST_SKIPPED",
                {
                    "strategy_id": proposal.strategy_id,
                    "param": proposal.param,
                    "reason": "unknown param spec",
                },
            )
            return None
        current_value = float(spec.default)
        if self.engine_state_repo is not None:
            try:
                overrides = await self.engine_state_repo.get(
                    f"strategy_{proposal.strategy_id}_tuned_params"
                )
                if isinstance(overrides, dict):
                    v = overrides.get(proposal.param)
                    if isinstance(v, (int, float)):
                        current_value = float(v)
            except Exception:
                pass

        try:
            verdict = await self.validator.validate(
                strategy_id=proposal.strategy_id,
                param=proposal.param,
                current_value=current_value,
                proposed_value=float(proposal.proposed_value),
            )
        except Exception as e:
            log.warning("self_refine.backtest_err", err=str(e))
            return None

        result = {
            "strategy_id": proposal.strategy_id,
            "param": proposal.param,
            "current_value": current_value,
            "proposed_value": float(proposal.proposed_value),
            "verdict": verdict.verdict,
            "sharpe_current": verdict.sharpe_current,
            "sharpe_proposed": verdict.sharpe_proposed,
            "reason_from_claude": proposal.reason,
        }
        await self._audit("LLM_SELF_REFINE_BACKTEST_RAN", result)
        return result

    async def _stamp_proposal_type(
        self, review_id: int, proposal_type: str
    ) -> None:
        """Set `pending_review.proposal_type` directly. The repo's
        existing `create()` defaults to 'TRADE'; we update post-insert
        so we don't have to expand the repo's signature mid-stream."""
        repo = self.pending_review_repo
        try:
            from app.db.models import PendingReviewModel  # local import

            db = getattr(repo, "db", None)
            if db is None:
                return
            async with db.session() as s:
                row = await s.get(PendingReviewModel, review_id)
                if row is None:
                    return
                row.proposal_type = proposal_type
                await s.commit()
        except Exception as e:
            log.warning("self_refine.stamp_err", err=str(e))
