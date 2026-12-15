"""Audit log API (P.17.4).

Exposes the hash-chained audit trail to the operator UI so they can
review per-strategy decisions without tailing JSONL files.

Endpoints:

  GET /api/audit/recent?limit=100
      → most recent N rows
  GET /api/audit/recent?action_prefix=LLM_&limit=50
      → all rows whose `action` starts with LLM_ (covers
        LLM_THESIS_PASS / REJECTED / BELOW_THRESHOLD / SKIPPED)
  GET /api/audit/recent?action=HITL_REVIEW_REQUESTED,HITL_DECISION
      → exact-match list

The dashboard uses this to power the AuditLogPanel — the operator's
"why didn't LlmEventStrategy fire today?" answer.

The endpoint is read-only. Audit rows are NEVER mutated through this
API; the hash chain is append-only.
"""
from __future__ import annotations

from datetime import UTC
from typing import Any

from fastapi import APIRouter, Request

router = APIRouter(prefix="/api/audit", tags=["audit"])


def _repo(request: Request):
    return getattr(request.app.state, "audit_repo", None)


def _serialize(row) -> dict[str, Any]:
    # P.45 — audit rows persist the hash-chain ENVELOPE
    # ({payload, prev_hash, entry_hash}) in `payload_json`. The display
    # API must return the inner EVENT payload, not the envelope —
    # otherwise every consumer that reads `payload.symbol` /
    # `payload.strategy_id` (DecisionFeed, AuditDrawer) sees `undefined`
    # because the real fields are one level deeper. Chain verification
    # uses the separate /verify-chain endpoint, so unwrapping here is
    # display-only and lossless. Guarded on the genuine envelope shape
    # so a normal payload that merely has a "payload" key is untouched.
    payload = row.payload_json or {}
    if (
        isinstance(payload, dict)
        and "payload" in payload
        and "entry_hash" in payload
    ):
        inner = payload.get("payload")
        payload = inner if isinstance(inner, dict) else {}
    return {
        "id": int(row.id),
        # P.86 — naive-UTC ts gets its offset stamped so the frontend
        # can render it in ET instead of showing raw UTC digits.
        "ts": (
            row.ts.replace(tzinfo=UTC).isoformat()
            if row.ts is not None and row.ts.tzinfo is None
            else (row.ts.isoformat() if row.ts else None)
        ),
        "action": row.action,
        "user": row.user,
        "payload": payload,
    }


@router.get("/recent")
async def recent(
    request: Request,
    limit: int = 100,
    action: str | None = None,         # comma-separated exact-match list
    action_prefix: str | None = None,  # e.g. "LLM_"
) -> dict[str, Any]:
    repo = _repo(request)
    if repo is None:
        return {"status": "no_db", "items": []}

    limit = max(1, min(500, int(limit)))
    actions = (
        [a.strip() for a in action.split(",") if a.strip()]
        if action
        else None
    )

    if actions or action_prefix:
        rows = await repo.filter(
            actions=actions,
            action_prefix=action_prefix,
            limit=limit,
        )
    else:
        rows = await repo.recent(limit=limit)

    return {
        "status": "ok",
        "items": [_serialize(r) for r in rows],
    }


@router.get("/verify-chain")
async def verify_chain(
    request: Request, full: bool = False
) -> dict[str, Any]:
    """Verify the current month's hash-chained audit JSONL (P.24, gap U5).

    P.41.G G8 — defaults to a 5000-entry soft cap so routine dashboard
    polling doesn't hang on year-end-grade chains. Pass `?full=1` for
    a full pass when the operator explicitly requests it.

    Returns `{status: "ok"|"failed"|"no_logger"|"no_file", ok: bool,
    detail: str|null, file: str|null, full: bool}`. Cheap to call.
    """
    logger = getattr(request.app.state, "audit_logger", None)
    if logger is None:
        return {
            "status": "no_logger",
            "ok": False,
            "detail": "audit logger not wired",
            "file": None,
            "full": full,
        }
    try:
        path = logger._month_path()
    except Exception:
        path = None
    file_str = str(path) if path is not None else None
    if path is None or not path.exists():
        return {
            "status": "no_file",
            "ok": True,
            "detail": "no audit entries written yet this month",
            "file": file_str,
            "full": full,
        }
    try:
        ok, detail = logger.verify_chain(
            path, max_entries=None if full else logger.DEFAULT_VERIFY_MAX_ENTRIES,
        )
    except Exception as e:
        return {
            "status": "failed",
            "ok": False,
            "detail": f"verify raised: {e}",
            "file": file_str,
            "full": full,
        }
    return {
        "status": "ok" if ok else "failed",
        "ok": bool(ok),
        "detail": detail,
        "file": file_str,
        "full": full,
    }


@router.get("/llm-cost")
async def llm_cost(request: Request) -> dict[str, Any]:
    """Surface the trailing-30-day LLM spend governor decision so the UI
    can render a budget bar without re-running the math client-side.

    P.27.A — also returns `per_feature` breakdown so the LearningCard
    can show "tier_4_critique: $12 / $50" alongside the global gauge.
    """
    state = request.app.state
    repo = getattr(state, "engine_state_repo", None)
    governor = getattr(state, "llm_cost_governor", None)
    if repo is None or governor is None:
        return {"status": "no_governor"}

    try:
        daily = await repo.get("llm_spend_daily")
    except Exception:
        daily = None
    if not isinstance(daily, dict):
        daily = {}
    decision = governor.decide(daily_spend=daily)
    per_feature: dict[str, Any] = {}
    try:
        per_feature = governor.per_feature_breakdown(daily_spend=daily)
    except Exception:
        per_feature = {}
    return {
        "status": "ok",
        "cumulative_usd": decision.cumulative_usd,
        "budget_usd": decision.budget_usd,
        "pct_of_budget": decision.pct_of_budget,
        "action": decision.action,
        "reason": decision.reason,
        "daily": daily,
        "per_feature": per_feature,
    }
