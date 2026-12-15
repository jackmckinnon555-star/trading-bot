"""P.40 — SupportAgent orchestrator.

Glues prompts.py + AnthropicClient + LlmCostGovernor + file_reader +
SupportHistory + audit_logger + pending_review_repo into the three
operator-facing entry points:

  * diagnose(question)       — read-only; returns DiagnoseAnswer
  * propose_patch(report)    — generates PatchProposal; queues to HITL
  * propose_feature(spec)    — generates FeatureProposal scope-stage

All Anthropic calls pass `feature="support_agent"` so cost is
governed by `LlmCostGovernor`'s per-feature cap. When the governor
returns DISABLE, all PATCH/FEATURE flows refuse; DIAGNOSE
gracefully returns a "support agent disabled — feature cap reached"
answer rather than failing.

Strict-JSON parsing: any malformed Claude response is dropped with
a `SUPPORT_AGENT_PARSE_ERROR` audit row. Mirrors the
`self_refine_analyzer.py` pattern exactly.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import structlog
from pydantic import ValidationError

from app.modules.strategies.llm_cost_governor import (
    feature_budget_decision,
    is_budget_unavailable,
)
from app.modules.support_agent.file_reader import read_file
from app.modules.support_agent.history import SupportEntry, SupportHistory
from app.modules.support_agent.prompts import (
    build_user_prompt,
    system_prompt_diagnose,
    system_prompt_feature,
    system_prompt_patch,
)
from app.modules.support_agent.schema import (
    DiagnoseAnswer,
    FeatureProposal,
    FileRead,
    PatchProposal,
)

log = structlog.get_logger("support_agent.agent")


# ---------------------------------------------------------------------------
# Result containers


@dataclass(slots=True)
class DiagnoseResult:
    ok: bool
    answer: DiagnoseAnswer | None
    parse_error: str | None = None
    governor_action: str = "OK"
    raw_response: str | None = None


@dataclass(slots=True)
class PatchProposalResult:
    ok: bool
    proposal: PatchProposal | None
    review_id: int | None = None
    parse_error: str | None = None
    governor_action: str = "OK"
    refused_reason: str | None = None  # e.g. "live_mode", "denylist_attempt"


@dataclass(slots=True)
class FeatureProposalResult:
    ok: bool
    proposal: FeatureProposal | None
    review_id: int | None = None
    parse_error: str | None = None
    governor_action: str = "OK"
    refused_reason: str | None = None


# ---------------------------------------------------------------------------
# Agent


_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*\n(.*?)\n```", re.DOTALL)


def _extract_json(raw: str) -> str | None:
    """Tolerant JSON extractor: accepts bare JSON OR a fenced ```json``` block.
    Returns the JSON substring or None.
    """
    if not raw:
        return None
    raw = raw.strip()
    if raw.startswith("{"):
        return raw
    m = _FENCED_JSON_RE.search(raw)
    if m:
        return m.group(1).strip()
    # First-bracket-to-last-bracket fallback
    first = raw.find("{")
    last = raw.rfind("}")
    if first >= 0 and last > first:
        return raw[first : last + 1]
    return None


class SupportAgent:
    """Operator-gated coding-agent surface."""

    def __init__(
        self,
        *,
        anthropic_client,        # AnthropicClient
        cost_governor=None,       # LlmCostGovernor | None
        engine_state_repo=None,   # for governor + history persistence
        audit_logger=None,        # AuditLogger
        pending_review_repo=None, # PendingReviewRepo
        history: SupportHistory | None = None,
        feature_key: str = "support_agent",
        max_files_per_call: int = 5,
    ) -> None:
        self.anthropic = anthropic_client
        self.governor = cost_governor
        self.engine_state_repo = engine_state_repo
        self.audit = audit_logger
        self.pending_review = pending_review_repo
        self.history = history or SupportHistory(engine_state_repo=engine_state_repo)
        self.feature = feature_key
        self.max_files_per_call = max_files_per_call

    # ─────────────────────── governor gate ───────────────────────

    _last_governor_reason: str | None = None

    async def _governor_action(self) -> str:
        """Returns 'OK' | 'WARN' | 'DISABLE'. Falls back to 'OK' when
        governor isn't wired (e.g. tests).

        An unreadable spend record, or a governor that can't decide,
        refuses the call. They used to count as zero spend, so this feature
        kept spending while LLM_EVENT and the other features refused. The
        reason is kept so a refusal isn't reported as a reached cap.
        """
        self._last_governor_reason = None
        if self.governor is None or self.engine_state_repo is None:
            return "OK"
        action, reason, _spent = await feature_budget_decision(
            self.engine_state_repo, feature=self.feature, governor=self.governor
        )
        self._last_governor_reason = reason
        return action

    async def _audit_refusal(self, mode: str, extra: dict[str, Any] | None = None) -> bool:
        """Audit a budget refusal under the right name. True when the budget
        could not be read (as opposed to a reached cap)."""
        unavailable = is_budget_unavailable(self._last_governor_reason)
        await self._audit(
            "SUPPORT_AGENT_BUDGET_UNAVAILABLE" if unavailable else "SUPPORT_AGENT_DISABLED_BY_GOVERNOR",
            {"mode": mode, **(extra or {}), "reason": self._last_governor_reason},
        )
        return unavailable

    # ─────────────────────── audit + history ───────────────────────

    async def _audit(self, action: str, payload: dict[str, Any] | None = None) -> None:
        if self.audit is None:
            return
        try:
            await self.audit.record(action=action, user="operator", payload=payload or {})
        except Exception as e:
            log.warning("support_agent.audit_err", action=action, err=str(e))

    # ─────────────────────── file reads (allowlist-gated) ───────────────────────

    def _read_files(self, requests: list[FileRead]) -> str:
        """Returns a joined `<FILE path="..."> ... </FILE>` block ready
        to splice into the user prompt. Drops denylist + outside-root
        + always-refused with an inline marker so Claude knows not to
        rely on them.

        Caps at `max_files_per_call` to bound prompt size.
        """
        chunks: list[str] = []
        for req in requests[: self.max_files_per_call]:
            res = read_file(req.path)
            if res.verdict == "ok":
                chunks.append(
                    f'<FILE path="{res.path}" lines="{res.line_count}"'
                    f'{" truncated=\"1\"" if res.truncated else ""}>\n'
                    f"{res.content}\n"
                    "</FILE>"
                )
            elif res.verdict == "denylist":
                # Read-allowed for DIAGNOSE; mark accordingly.
                chunks.append(
                    f'<FILE path="{res.path}" denylist="1" lines="{res.line_count}">\n'
                    f"{res.content}\n"
                    "</FILE>"
                )
            else:
                chunks.append(
                    f'<FILE path="{res.path}" verdict="{res.verdict}" '
                    f'reason="{(res.reason or "").replace(chr(34), "")}"/>'
                )
        return "\n".join(chunks)

    # ─────────────────────── DIAGNOSE ───────────────────────

    async def diagnose(
        self,
        *,
        question: str,
        file_hints: list[str] | None = None,
        health_signals: dict[str, Any] | None = None,
        audit_rows_summary: str | None = None,
    ) -> DiagnoseResult:
        """Read-only flow. Returns a parsed `DiagnoseAnswer`.

        `file_hints` is an optional list of relative paths the operator
        (or a previous turn's `files_read` field) suggested as relevant.
        Actual file reads happen via the agent's standard read-file
        primitive, which is allowlist-gated.
        """
        action = await self._governor_action()
        if action == "DISABLE":
            unavailable = await self._audit_refusal("DIAGNOSE", {"feature": self.feature})
            return DiagnoseResult(
                ok=False, answer=None, governor_action="DISABLE",
                parse_error="LLM budget unavailable" if unavailable else "governor disabled",
            )

        history_block = await self.history.render_for_prompt(k=8)
        files_block = ""
        if file_hints:
            reqs = [FileRead(path=p, reason="operator/follow-up hint") for p in file_hints]
            files_block = self._read_files(reqs)

        health_block = (
            json.dumps(health_signals, indent=2, default=str)
            if health_signals else ""
        )
        user_prompt = build_user_prompt(
            question=question,
            history_block=history_block,
            files_block=files_block,
            health_block=health_block,
            audit_block=audit_rows_summary or "",
            mode_label="DIAGNOSE",
        )

        raw = await self.anthropic.synthesize(
            system_prompt=system_prompt_diagnose(),
            user_prompt=user_prompt,
            max_tokens=2000,
            temperature=0.2,
            feature=self.feature,
        )
        if raw is None:
            await self._audit("SUPPORT_AGENT_LLM_UNAVAILABLE", {"mode": "DIAGNOSE"})
            return DiagnoseResult(ok=False, answer=None, parse_error="anthropic_unavailable")

        json_str = _extract_json(raw)
        if json_str is None:
            await self._audit("SUPPORT_AGENT_PARSE_ERROR",
                              {"mode": "DIAGNOSE", "raw_preview": raw[:300]})
            return DiagnoseResult(
                ok=False, answer=None, parse_error="no_json_block",
                raw_response=raw, governor_action=action,
            )

        try:
            answer = DiagnoseAnswer.model_validate_json(json_str)
        except ValidationError as e:
            await self._audit("SUPPORT_AGENT_PARSE_ERROR",
                              {"mode": "DIAGNOSE", "err": str(e)[:500]})
            return DiagnoseResult(
                ok=False, answer=None, parse_error=str(e),
                raw_response=raw, governor_action=action,
            )

        # Ledger
        await self._audit("SUPPORT_AGENT_DIAGNOSE", {
            "question_summary": answer.question_summary,
            "n_files_read": len(answer.files_read),
            "confidence": answer.confidence,
        })
        await self.history.append(SupportEntry(
            ts=datetime.now(UTC).isoformat(),
            mode="DIAGNOSE",
            question_summary=answer.question_summary,
            response_summary=answer.answer_md[:200],
            n_files_read=len(answer.files_read),
            governor_action=action,
        ))
        return DiagnoseResult(ok=True, answer=answer, governor_action=action)

    # ─────────────────────── PROPOSE_PATCH ───────────────────────

    async def propose_patch(
        self,
        *,
        bug_report: str,
        mode: str = "DEMO",
        file_hints: list[str] | None = None,
    ) -> PatchProposalResult:
        """Generate a PatchProposal. Refused in LIVE mode."""
        if (mode or "").upper() == "LIVE":
            await self._audit("SUPPORT_AGENT_REFUSED_LIVE_MODE",
                              {"mode": "PATCH"})
            return PatchProposalResult(
                ok=False, proposal=None, refused_reason="live_mode",
            )

        action = await self._governor_action()
        if action == "DISABLE":
            unavailable = await self._audit_refusal("PATCH")
            return PatchProposalResult(
                ok=False, proposal=None, governor_action="DISABLE",
                refused_reason="governor_unavailable" if unavailable else "governor_disabled",
            )

        history_block = await self.history.render_for_prompt(k=8)
        files_block = ""
        if file_hints:
            reqs = [FileRead(path=p, reason="operator hint") for p in file_hints]
            files_block = self._read_files(reqs)

        user_prompt = build_user_prompt(
            question=bug_report,
            history_block=history_block,
            files_block=files_block,
            mode_label="PATCH",
        )

        raw = await self.anthropic.synthesize(
            system_prompt=system_prompt_patch(),
            user_prompt=user_prompt,
            max_tokens=4000,
            temperature=0.2,
            feature=self.feature,
        )
        if raw is None:
            return PatchProposalResult(
                ok=False, proposal=None, parse_error="anthropic_unavailable",
            )

        json_str = _extract_json(raw)
        if json_str is None:
            await self._audit("SUPPORT_AGENT_PARSE_ERROR",
                              {"mode": "PATCH", "raw_preview": raw[:300]})
            return PatchProposalResult(
                ok=False, proposal=None, parse_error="no_json_block",
            )

        try:
            proposal = PatchProposal.model_validate_json(json_str)
        except ValidationError as e:
            await self._audit("SUPPORT_AGENT_PARSE_ERROR",
                              {"mode": "PATCH", "err": str(e)[:500]})
            return PatchProposalResult(
                ok=False, proposal=None, parse_error=str(e),
            )

        # Queue through HITL
        review_id: int | None = None
        if self.pending_review is not None:
            try:
                review_id = await self.pending_review.create(
                    tenant_id="default",
                    strategy_id="SUPPORT_AGENT",
                    symbol=None,
                    side=None,
                    proposal_json=proposal.model_dump_json(),
                    rationale=proposal.summary,
                    confidence=proposal.confidence,
                    extra_json=json.dumps({"impact_areas": proposal.impact_areas}),
                    proposal_type="SUPPORT_PATCH",
                    window_seconds=86400,  # 24h to review code patches
                )
            except Exception as e:
                log.warning("support_agent.pending_review_err", err=str(e))

        await self._audit("SUPPORT_AGENT_PATCH_PROPOSED", {
            "summary": proposal.summary,
            "n_hunks": len(proposal.hunks),
            "n_new_tests": len(proposal.new_tests),
            "review_id": review_id,
            "confidence": proposal.confidence,
        })
        await self.history.append(SupportEntry(
            ts=datetime.now(UTC).isoformat(),
            mode="PATCH",
            question_summary=bug_report[:200],
            response_summary=proposal.summary,
            n_files_read=len(proposal.hunks),
            review_id=review_id,
            governor_action=action,
        ))
        return PatchProposalResult(
            ok=True, proposal=proposal, review_id=review_id,
            governor_action=action,
        )

    # ─────────────────────── PROPOSE_FEATURE ───────────────────────

    async def propose_feature(
        self,
        *,
        feature_request: str,
        mode: str = "DEMO",
    ) -> FeatureProposalResult:
        """Generate a FeatureProposal scope-stage. Refused in LIVE."""
        if (mode or "").upper() == "LIVE":
            await self._audit("SUPPORT_AGENT_REFUSED_LIVE_MODE",
                              {"mode": "FEATURE"})
            return FeatureProposalResult(
                ok=False, proposal=None, refused_reason="live_mode",
            )

        action = await self._governor_action()
        if action == "DISABLE":
            unavailable = await self._audit_refusal("FEATURE")
            return FeatureProposalResult(
                ok=False, proposal=None, governor_action="DISABLE",
                refused_reason="governor_unavailable" if unavailable else "governor_disabled",
            )

        history_block = await self.history.render_for_prompt(k=8)
        user_prompt = build_user_prompt(
            question=feature_request,
            history_block=history_block,
            mode_label="FEATURE",
        )

        raw = await self.anthropic.synthesize(
            system_prompt=system_prompt_feature(),
            user_prompt=user_prompt,
            max_tokens=2500,
            temperature=0.2,
            feature=self.feature,
        )
        if raw is None:
            return FeatureProposalResult(
                ok=False, proposal=None, parse_error="anthropic_unavailable",
            )

        json_str = _extract_json(raw)
        if json_str is None:
            await self._audit("SUPPORT_AGENT_PARSE_ERROR",
                              {"mode": "FEATURE", "raw_preview": raw[:300]})
            return FeatureProposalResult(
                ok=False, proposal=None, parse_error="no_json_block",
            )

        try:
            proposal = FeatureProposal.model_validate_json(json_str)
        except ValidationError as e:
            await self._audit("SUPPORT_AGENT_PARSE_ERROR",
                              {"mode": "FEATURE", "err": str(e)[:500]})
            return FeatureProposalResult(
                ok=False, proposal=None, parse_error=str(e),
            )

        review_id: int | None = None
        if self.pending_review is not None:
            try:
                review_id = await self.pending_review.create(
                    tenant_id="default",
                    strategy_id="SUPPORT_AGENT",
                    symbol=None,
                    side=None,
                    proposal_json=proposal.model_dump_json(),
                    rationale=proposal.title,
                    confidence=proposal.confidence,
                    extra_json=json.dumps({"risks": proposal.risks}),
                    proposal_type="SUPPORT_FEATURE_SCOPE",
                    window_seconds=86400,
                )
            except Exception as e:
                log.warning("support_agent.pending_review_err", err=str(e))

        await self._audit("SUPPORT_AGENT_FEATURE_PROPOSED", {
            "title": proposal.title,
            "estimated_diff_lines": proposal.estimated_diff_lines,
            "review_id": review_id,
        })
        await self.history.append(SupportEntry(
            ts=datetime.now(UTC).isoformat(),
            mode="FEATURE",
            question_summary=feature_request[:200],
            response_summary=proposal.title,
            n_files_read=len(proposal.file_plan),
            review_id=review_id,
            governor_action=action,
        ))
        return FeatureProposalResult(
            ok=True, proposal=proposal, review_id=review_id,
            governor_action=action,
        )
