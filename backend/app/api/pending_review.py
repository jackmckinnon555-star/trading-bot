"""Pending-review API — operator UI for HITL gate.

Endpoints (per pivot plan §T1.D / §P.13.3):

  GET  /api/pending-review                     → list all PENDING rows
  GET  /api/pending-review/recent              → list recent rows incl. decided
  POST /api/pending-review/{id}/decide         → APPROVE or REJECT a row

`POST .../decide` does NOT submit the proposal to the executor on its
own — it just flips the decision flag. The orchestrator's parking loop
polls for APPROVED rows on its next tick and dispatches them through
the normal proposal pipeline. This decouples operator UX latency from
the trading loop and keeps the audit chain clean (a separate
`HITL_DECISION` audit row precedes the eventual `STRATEGY_TRADE_SUBMITTED`).
"""
from __future__ import annotations

import contextlib
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.db.repos.pending_review_repo import (
    APPROVED,
    PENDING,
    REJECTED,
    PendingReviewRepo,
)

router = APIRouter(prefix="/api/pending-review", tags=["pending_review"])


def _repo(request: Request) -> PendingReviewRepo | None:
    """P.28.A3 — read the lifespan-owned repo from app.state.

    Falls back to constructing a fresh repo only when the lifespan
    hasn't wired it (e.g. very early during boot or in some test
    fixtures that build the API without full lifespan). The fallback
    preserves backward compatibility while the centralized instance
    is the canonical one for production.
    """
    repo = getattr(request.app.state, "pending_review_repo", None)
    if repo is not None:
        return repo
    db = getattr(request.app.state, "db", None)
    if db is None:
        return None
    return PendingReviewRepo(db)


def _tenant(request: Request) -> str:
    orch = getattr(request.app.state, "orchestrator", None)
    if orch is not None and getattr(orch, "tenant_id", None):
        return orch.tenant_id
    return "default"


# ─────────────────────── responses ───────────────────────


class PendingReviewOut(BaseModel):
    id: int
    tenant_id: str
    strategy_id: str
    symbol: str
    side: Literal["BUY", "SELL"]
    proposed_at: str
    decision_window_until: str
    decision: Literal["PENDING", "APPROVED", "REJECTED", "EXPIRED"]
    decided_at: str | None
    decided_by: str | None
    decided_reason: str | None
    rationale: str | None
    confidence: float | None
    extra: dict[str, Any] | None
    # P.26 — discriminator. Default 'TRADE' for back-compat with the
    # existing UI that doesn't know about the column yet.
    proposal_type: str = "TRADE"
    # P.101 B3 — the mode the proposal was made in (None on pre-p50.1 rows).
    mode: str | None = None


def _serialize(row) -> PendingReviewOut:
    return PendingReviewOut(
        id=int(row.id),
        tenant_id=row.tenant_id,
        strategy_id=row.strategy_id,
        symbol=row.symbol,
        side=row.side,  # type: ignore[arg-type]
        proposed_at=row.proposed_at.isoformat() if row.proposed_at else "",
        decision_window_until=(
            row.decision_window_until.isoformat()
            if row.decision_window_until else ""
        ),
        decision=row.decision,  # type: ignore[arg-type]
        decided_at=row.decided_at.isoformat() if row.decided_at else None,
        decided_by=row.decided_by,
        decided_reason=row.decided_reason,
        rationale=row.rationale,
        confidence=row.confidence,
        extra=row.extra_json or {},
        proposal_type=getattr(row, "proposal_type", "TRADE") or "TRADE",
        mode=(
            str((row.extra_json or {}).get("mode") or "").upper() or None
            if isinstance(row.extra_json, dict)
            else None
        ),
    )


# ─────────────────────── GET ───────────────────────


@router.get("")
async def list_pending(
    request: Request,
    strategy_id: str | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    repo = _repo(request)
    if repo is None:
        return {"status": "no_db", "items": []}
    rows = await repo.list_pending(
        tenant_id=_tenant(request),
        strategy_id=strategy_id,
        limit=limit,
    )
    return {
        "status": "ok",
        "tenant_id": _tenant(request),
        "items": [_serialize(r).model_dump() for r in rows],
    }


@router.get("/recent")
async def list_recent(
    request: Request,
    limit: int = 50,
) -> dict[str, Any]:
    repo = _repo(request)
    if repo is None:
        return {"status": "no_db", "items": []}
    rows = await repo.list_recent(tenant_id=_tenant(request), limit=limit)
    return {
        "status": "ok",
        "items": [_serialize(r).model_dump() for r in rows],
    }


# ─────────────────────── POST decide ───────────────────────


class DecideIn(BaseModel):
    decision: Literal["APPROVE", "REJECT"]
    reason: str | None = Field(default=None, max_length=500)
    by: str = Field(default="operator", max_length=50)


@router.post("/{review_id}/decide")
async def decide(
    review_id: int,
    body: DecideIn,
    request: Request,
) -> dict[str, Any]:
    repo = _repo(request)
    if repo is None:
        raise HTTPException(status_code=503, detail="db not wired")
    target_decision = APPROVED if body.decision == "APPROVE" else REJECTED
    row = await repo.decide(
        review_id,
        decision=target_decision,
        by=body.by,
        reason=body.reason,
    )
    if row is None:
        raise HTTPException(status_code=404, detail=f"review {review_id} not found")
    if row.decision == PENDING:
        # Race: another caller decided between our read and our write.
        raise HTTPException(
            status_code=409, detail=f"review {review_id} no longer PENDING"
        )

    # Audit-log the decision so post-hoc review of the operator's choices
    # is hash-chained alongside the trade history. The orchestrator picks
    # up APPROVED rows on its next tick (T1.D.4 wiring).
    audit = getattr(request.app.state, "audit_logger", None)
    if audit is not None:
        with contextlib.suppress(Exception):
            await audit.record(
                action="HITL_DECISION",
                user=body.by,
                payload={
                    "review_id": review_id,
                    "decision": row.decision,
                    "reason": body.reason,
                    "strategy_id": row.strategy_id,
                    "symbol": row.symbol,
                    "side": row.side,
                    "proposal_type": getattr(row, "proposal_type", "TRADE"),
                },
            )

    # P.26 — when an APPROVED row is a Tier-4 self-refine proposal
    # (PARAM_ADJUSTMENT / STRATEGY_DISABLE / STRATEGY_ENABLE), apply
    # the underlying change immediately. TRADE rows are still consumed
    # by the orchestrator's next tick; this branch only handles the
    # non-trade families.
    applied_payload: dict[str, Any] = {}
    if (
        row.decision == APPROVED
        and getattr(row, "proposal_type", "TRADE") != "TRADE"
    ):
        applied_payload = await _apply_meta_proposal(row, request)

    # P.29 / §P.28.B2 — open a counterfactual fork on Tier-4
    # decisions so the operator can see "what would the rejected
    # path have done?" 7 days from now. Both APPROVED and REJECTED
    # decisions spawn a fork — the verdict at collapse time tells
    # the operator whether their decision was right.
    fork_runner = getattr(request.app.state, "counterfactual_fork_runner", None)
    proposal_type = getattr(row, "proposal_type", "TRADE")
    # P.91 Batch 4 — a LIVE-refused STRATEGY_ENABLE changed nothing; a fork
    # claiming "the strategy was enabled" would be a false counterfactual.
    _refused = bool(isinstance(applied_payload, dict) and applied_payload.get("refused"))
    if (
        fork_runner is not None
        and not _refused
        and proposal_type in {"PARAM_ADJUSTMENT", "STRATEGY_DISABLE", "STRATEGY_ENABLE"}
    ):
        try:
            extra = (row.extra_json or {}) if isinstance(row.extra_json, dict) else {}
            await fork_runner.open_for_review(
                review_id=int(row.id),
                strategy_id=row.strategy_id,
                proposal_kind=proposal_type,
                proposed_change=dict(extra),
            )
        except Exception:
            pass

    return {
        "ok": True,
        "id": review_id,
        "decision": row.decision,
        "decided_at": row.decided_at.isoformat() if row.decided_at else None,
        "proposal_type": getattr(row, "proposal_type", "TRADE"),
        "applied": applied_payload,
    }


async def _apply_meta_proposal(row, request: Request) -> dict[str, Any]:
    """Execute an approved Tier-4 meta proposal.

    Returns a dict summarising what got applied (so the API caller —
    typically the frontend — can show "→ applied X" in the UI).
    """
    state = request.app.state
    audit = getattr(state, "audit_logger", None)
    repo = getattr(state, "engine_state_repo", None)
    orchestrator = getattr(state, "orchestrator", None)

    extra = (row.extra_json or {}) if isinstance(row.extra_json, dict) else {}
    ptype = extra.get("proposal_type") or getattr(row, "proposal_type", "")

    async def _audit(action: str, payload: dict[str, Any]) -> None:
        if audit is None:
            return
        with contextlib.suppress(Exception):
            await audit.record(action=action, user="self_refine", payload=payload)

    if ptype == "PARAM_ADJUSTMENT":
        # Defence: apply the proposed value via the same engine_state
        # path the Tier-2 tuner uses. We DON'T re-run the bounds
        # asserts here because Tier-4 is operator-blessed and may go
        # outside the Tier-2 band — but we DO clamp to the absolute
        # min/max so a typo'd Claude proposal can't wedge the strategy.
        from app.modules.strategies.learning_bounds import lookup_param

        param_name = extra.get("param")
        to_value = extra.get("to_value")
        if (
            isinstance(param_name, str)
            and isinstance(to_value, (int, float))
            and repo is not None
        ):
            spec = lookup_param(row.strategy_id, param_name)
            if spec is not None:
                clamped = max(spec.min_value, min(spec.max_value, float(to_value)))
                key = f"strategy_{row.strategy_id}_tuned_params"
                try:
                    existing = await repo.get(key)
                except Exception:
                    existing = None
                overrides = dict(existing) if isinstance(existing, dict) else {}
                overrides[f"{param_name}_prior"] = overrides.get(
                    param_name, spec.default
                )
                overrides[param_name] = clamped
                with contextlib.suppress(Exception):
                    await repo.set(key, overrides)
                await _audit(
                    "PARAM_ADJUSTMENT_APPLIED",
                    {
                        "review_id": int(row.id),
                        "strategy_id": row.strategy_id,
                        "param": param_name,
                        "from_value": extra.get("from_value"),
                        "to_value": clamped,
                        "reason": row.decided_reason,
                    },
                )
                return {
                    "kind": "PARAM_ADJUSTMENT",
                    "strategy_id": row.strategy_id,
                    "param": param_name,
                    "to_value": clamped,
                }

    if ptype == "STRATEGY_DISABLE":
        if orchestrator is not None:
            with contextlib.suppress(Exception):
                orchestrator.disable(
                    row.strategy_id,
                    reason=f"hitl_disable: {row.decided_reason or 'self_refine'}",
                )
        await _audit(
            "STRATEGY_DISABLED_BY_REFINE",
            {
                "review_id": int(row.id),
                "strategy_id": row.strategy_id,
                "reason": row.decided_reason,
            },
        )
        return {"kind": "STRATEGY_DISABLE", "strategy_id": row.strategy_id}

    if ptype == "STRATEGY_ENABLE":
        # P.91 Batch 4 — in LIVE, real money is armed ONLY through the
        # guarded readiness path (`live_enable.guarded_enable`: structural
        # refusals + verified alert channel + the paper-consistency gate +
        # a typed operator confirm). An approved self-refine proposal must
        # NOT be a back door around it — refuse, audit, and report
        # `refused` so the caller skips the counterfactual fork.
        _mode = str(getattr(getattr(state, "settings", None), "mode", "") or "").upper()
        if _mode == "LIVE":
            await _audit(
                "STRATEGY_ENABLE_REFUSED_LIVE",
                {
                    "review_id": int(row.id),
                    "strategy_id": row.strategy_id,
                    "reason": row.decided_reason,
                    "note": "LIVE enables go through the Go LIVE readiness panel only",
                },
            )
            return {
                "kind": "STRATEGY_ENABLE",
                "strategy_id": row.strategy_id,
                "refused": True,
                "refused_reason": "live_use_readiness_panel",
            }
        applied = False
        if orchestrator is not None and hasattr(orchestrator, "enable"):
            with contextlib.suppress(Exception):
                applied = bool(orchestrator.enable(row.strategy_id))
        # Only claim "enabled" when the orchestrator actually took it —
        # attribution keys on this action.
        if applied:
            await _audit(
                "STRATEGY_ENABLED_BY_REFINE",
                {
                    "review_id": int(row.id),
                    "strategy_id": row.strategy_id,
                    "reason": row.decided_reason,
                },
            )
        return {
            "kind": "STRATEGY_ENABLE",
            "strategy_id": row.strategy_id,
            "applied": applied,
        }

    if ptype == "SUPPORT_PATCH":
        # P.40 — operator approved a support-agent code patch.
        # Fire-and-forget: apply hunks → run pytest → on green keep,
        # on red revert. Status surfaces via /api/support/proposals/{id}/status.
        from app.modules.support_agent.runner import run_support_patch_apply

        proposal_json = getattr(row, "proposal_json", None)
        if not proposal_json:
            return {"kind": "SUPPORT_PATCH", "status": "skipped",
                    "reason": "missing_proposal_json"}

        # Background task — won't block the HTTP response
        import asyncio
        asyncio.create_task(
            run_support_patch_apply(
                review_id=int(row.id),
                proposal_json=proposal_json,
                state=state,
            ),
            name=f"support_patch.{row.id}",
        )
        await _audit(
            "SUPPORT_AGENT_PATCH_APPROVED_BY_OPERATOR",
            {
                "review_id": int(row.id),
                "rationale": row.decided_reason,
            },
        )
        return {
            "kind": "SUPPORT_PATCH",
            "review_id": int(row.id),
            "status": "applying",
        }

    return {}
