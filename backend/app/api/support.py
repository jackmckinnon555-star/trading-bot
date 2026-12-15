"""P.40 — In-app support agent API.

Endpoints:

  POST /api/support/diagnose                 → DiagnoseAnswer (read-only)
  POST /api/support/propose-patch            → queue a SUPPORT_PATCH for HITL
  POST /api/support/propose-feature          → queue a SUPPORT_FEATURE_SCOPE
  GET  /api/support/history?limit=N          → recent agent turns
  GET  /api/support/proposals/{id}/status    → patch-apply state machine
  GET  /api/support/proposals/status         → recent statuses
  POST /api/support/revert-last              → roll back the last applied patch
  GET  /api/support/health                   → governor + Anthropic availability

P.41.A.2 — tool-use loop session endpoints:

  POST /api/support/sessions                 → start a session (background task)
  GET  /api/support/sessions?limit=N         → recent sessions
  GET  /api/support/sessions/{id}            → session detail incl. events log

The DIAGNOSE / PROPOSE_PATCH / PROPOSE_FEATURE handlers delegate to
P.40's `SupportAgent` (kept for LIVE-mode HITL fallback). The new
`/sessions` endpoints drive the P.41 tool-use loop via
`AgentSession` and persist everything to the `agent_sessions`
table.
"""
from __future__ import annotations

import asyncio
import contextlib
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.modules.support_agent.agent import SupportAgent
from app.modules.support_agent.agent_session import AgentSession
from app.modules.support_agent.history import SupportHistory
from app.modules.support_agent.prompts import system_prompt_tool_use
from app.modules.support_agent.runner import (
    get_all_status,
    get_status,
)

router = APIRouter(prefix="/api/support", tags=["support"])


# ---------------------------------------------------------------------------
# Request bodies


class DiagnoseRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=4000)
    file_hints: list[str] = Field(default_factory=list, max_length=10)


class ProposePatchRequest(BaseModel):
    bug_report: str = Field(..., min_length=1, max_length=4000)
    file_hints: list[str] = Field(default_factory=list, max_length=10)


class ProposeFeatureRequest(BaseModel):
    feature_request: str = Field(..., min_length=1, max_length=4000)


# ---------------------------------------------------------------------------
# Helpers


def _build_agent(request: Request) -> SupportAgent | None:
    state = request.app.state
    anthropic = getattr(state, "anthropic_client", None) or getattr(state, "anthropic", None)
    if anthropic is None:
        return None
    repo = getattr(state, "engine_state_repo", None)
    history = SupportHistory(engine_state_repo=repo)
    return SupportAgent(
        anthropic_client=anthropic,
        cost_governor=getattr(state, "llm_cost_governor", None),
        engine_state_repo=repo,
        audit_logger=getattr(state, "audit_logger", None),
        pending_review_repo=getattr(state, "pending_review_repo", None),
        history=history,
    )


def _current_mode(request: Request) -> str:
    """Resolve the current mode (DEMO / PAPER / LIVE). Defaults to DEMO."""
    getattr(request.app.state, "engine_state_repo", None)
    settings = getattr(request.app.state, "settings", None)
    if settings is not None and getattr(settings, "mode", None):
        return str(settings.mode).upper()
    return "DEMO"


# ---------------------------------------------------------------------------
# Endpoints


@router.post("/diagnose")
async def diagnose(req: DiagnoseRequest, request: Request) -> dict[str, Any]:
    agent = _build_agent(request)
    if agent is None:
        return {
            "ok": False,
            "reason": "anthropic_not_configured",
            "answer": None,
        }

    health_signals: dict[str, Any] = {}
    try:
        # Hand the agent the latest task heartbeats so it can spot dead loops
        repo = getattr(request.app.state, "heartbeat_repo", None)
        if repo is not None and hasattr(repo, "list_all"):
            heartbeats = await repo.list_all()
            # P.103 (CG3) — the dashboard's reading of each row, so the
            # agent never calls a loop starting inside its grace (or one
            # this session does not run) dead.
            from app.db.repos.heartbeat_repo import heartbeat_state

            health_signals = {
                "tasks": [
                    {"name": h.name, "alive": h.alive,
                     "state": heartbeat_state(h),
                     "safety": bool(getattr(h, "safety", False)),
                     "last_error": getattr(h, "last_error", None),
                     "last_heartbeat_ts": h.last_heartbeat_iso}
                    for h in heartbeats
                ],
            }
    except Exception:
        pass

    result = await agent.diagnose(
        question=req.question,
        file_hints=list(req.file_hints) or None,
        health_signals=health_signals,
    )
    return {
        "ok": result.ok,
        "answer": result.answer.model_dump() if result.answer else None,
        "parse_error": result.parse_error,
        "governor_action": result.governor_action,
    }


@router.post("/propose-patch")
async def propose_patch(req: ProposePatchRequest, request: Request) -> dict[str, Any]:
    mode = _current_mode(request)
    if mode == "LIVE":
        return {
            "ok": False,
            "refused_reason": "live_mode",
            "message": "Code modification refused in LIVE mode. Switch to DEMO/PAPER.",
        }

    agent = _build_agent(request)
    if agent is None:
        return {"ok": False, "reason": "anthropic_not_configured"}

    result = await agent.propose_patch(
        bug_report=req.bug_report,
        mode=mode,
        file_hints=list(req.file_hints) or None,
    )
    return {
        "ok": result.ok,
        "proposal": result.proposal.model_dump() if result.proposal else None,
        "review_id": result.review_id,
        "parse_error": result.parse_error,
        "governor_action": result.governor_action,
        "refused_reason": result.refused_reason,
    }


@router.post("/propose-feature")
async def propose_feature(
    req: ProposeFeatureRequest, request: Request,
) -> dict[str, Any]:
    mode = _current_mode(request)
    if mode == "LIVE":
        return {
            "ok": False,
            "refused_reason": "live_mode",
            "message": "Feature proposals refused in LIVE mode. Switch to DEMO/PAPER.",
        }

    agent = _build_agent(request)
    if agent is None:
        return {"ok": False, "reason": "anthropic_not_configured"}

    result = await agent.propose_feature(
        feature_request=req.feature_request,
        mode=mode,
    )
    return {
        "ok": result.ok,
        "proposal": result.proposal.model_dump() if result.proposal else None,
        "review_id": result.review_id,
        "parse_error": result.parse_error,
        "governor_action": result.governor_action,
        "refused_reason": result.refused_reason,
    }


@router.get("/history")
async def history(request: Request, limit: int = 16) -> dict[str, Any]:
    repo = getattr(request.app.state, "engine_state_repo", None)
    if repo is None:
        return {"status": "no_engine_state", "items": []}
    h = SupportHistory(engine_state_repo=repo)
    rows = await h.last_k(k=max(1, min(int(limit or 16), 32)))
    return {
        "status": "ok",
        "items": [r.to_dict() for r in rows],
    }


@router.get("/proposals/status")
async def all_statuses(request: Request, limit: int = 50) -> dict[str, Any]:
    items = await get_all_status(state=request.app.state, limit=int(limit))
    return {"status": "ok", "items": items}


@router.get("/proposals/{review_id}/status")
async def proposal_status(review_id: int, request: Request) -> dict[str, Any]:
    s = await get_status(review_id=int(review_id), state=request.app.state)
    if s is None:
        raise HTTPException(404, f"no status for review_id={review_id}")
    return {"status": "ok", "item": s}


@router.post("/revert-last")
async def revert_last(request: Request) -> dict[str, Any]:
    """One-click rollback of the most-recent applied patch.

    Reads `engine_state.support_agent_last_patch_originals` (set by the
    runner on a successful apply), writes the originals back, audits.
    """
    state = request.app.state
    repo = getattr(state, "engine_state_repo", None)
    if repo is None:
        raise HTTPException(503, "engine_state_repo unavailable")
    try:
        rec = await repo.get("support_agent_last_patch_originals")
    except Exception:
        rec = None
    if not isinstance(rec, dict):
        return {"ok": False, "reason": "no_recent_patch"}

    originals = rec.get("originals") or {}
    review_id = rec.get("review_id")
    if not isinstance(originals, dict) or not originals:
        return {"ok": False, "reason": "no_originals_recorded"}

    from app.modules.support_agent.file_reader import _project_root

    root = _project_root()
    reverted: list[str] = []
    failed: list[dict[str, str]] = []
    for rel_path, original_text in originals.items():
        if not isinstance(rel_path, str):
            continue
        target = (root / rel_path).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            failed.append({"path": rel_path, "reason": "outside_root"})
            continue
        try:
            if original_text is None:
                if target.exists():
                    target.unlink()
            else:
                target.write_text(original_text, encoding="utf-8")
            reverted.append(rel_path)
        except OSError as e:
            failed.append({"path": rel_path, "reason": f"write_err:{e!s}"})

    audit = getattr(state, "audit_logger", None)
    if audit is not None:
        with contextlib.suppress(Exception):
            await audit.record(
                action="SUPPORT_AGENT_PATCH_OPERATOR_REVERTED",
                user="operator",
                payload={"review_id": review_id, "n_reverted": len(reverted),
                         "n_failed": len(failed)},
            )

    # Clear the last-patch record so this is one-shot
    with contextlib.suppress(Exception):
        await repo.set("support_agent_last_patch_originals", {})

    return {
        "ok": len(failed) == 0,
        "review_id": review_id,
        "reverted": reverted,
        "failed": failed,
    }


@router.get("/health")
async def support_health(request: Request) -> dict[str, Any]:
    """Light status endpoint for the SupportDrawer to render mode + cap."""
    state = request.app.state
    anthropic = getattr(state, "anthropic_client", None) or getattr(state, "anthropic", None)
    governor = getattr(state, "llm_cost_governor", None)
    repo = getattr(state, "engine_state_repo", None)

    available = bool(anthropic and getattr(anthropic, "available", False))
    governor_action = "OK"
    governor_error: str | None = None
    feature_spend: float | None = 0.0
    feature_cap = 0.0
    if governor is not None and repo is not None:
        from app.modules.strategies.llm_cost_governor import (
            feature_budget_decision,
            is_budget_unavailable,
        )

        # The same gate the agent uses: an unreadable spend record or a
        # governor error reads DISABLE here too, with the cause, and no spend
        # figure (it isn't known) instead of "OK at $0.00".
        action, why, spent = await feature_budget_decision(
            repo, feature="support_agent", governor=governor
        )
        governor_action = action
        if is_budget_unavailable(why):
            governor_error = why
            feature_spend = None
        else:
            feature_spend = spent if spent is not None else 0.0
        with contextlib.suppress(Exception):
            feature_cap = float(
                governor.policy.feature_caps_usd.get("support_agent", 0.0)
            )

    return {
        "status": "ok",
        "anthropic_available": available,
        "mode": _current_mode(request),
        "governor_action": governor_action,
        "governor_error": governor_error,
        "feature_spend_usd": feature_spend,
        "feature_cap_usd": feature_cap,
    }


# ─────────────────────────────────────────────────────────────────
# P.41.A.2 — tool-use loop sessions
# ─────────────────────────────────────────────────────────────────


class SessionStartRequest(BaseModel):
    request_text: str = Field(..., min_length=1, max_length=4000)
    trigger_source: str = Field(default="operator_drawer", max_length=64)
    trigger_payload: dict[str, Any] | None = None


@router.post("/sessions")
async def start_session(
    req: SessionStartRequest, request: Request,
) -> dict[str, Any]:
    """Start a new tool-use loop session.

    Returns immediately with `{session_id, status: 'started'}`.
    The loop runs in the background; clients poll
    `GET /api/support/sessions/{id}` for status + events.
    """
    state = request.app.state
    anthropic = (
        getattr(state, "anthropic_client", None)
        or getattr(state, "anthropic", None)
    )
    if anthropic is None or not getattr(anthropic, "available", False):
        return {"ok": False, "reason": "anthropic_not_configured"}

    # The session loop spends under the support_agent budget. It never checked
    # it: a reached $30 cap, or an unreadable spend record, still ran a full
    # session. Refuse up front; the loop re-checks before every call.
    from app.modules.strategies.llm_cost_governor import (
        budget_check_for,
        feature_budget_decision,
        is_budget_unavailable,
    )

    _governor = getattr(state, "llm_cost_governor", None)
    _es = getattr(state, "engine_state_repo", None)
    _action, _why, _spent = await feature_budget_decision(
        _es, feature="support_agent", governor=_governor
    )
    if _action == "DISABLE":
        _unavailable = is_budget_unavailable(_why)
        _audit = getattr(state, "audit_logger", None)
        if _audit is not None:
            with contextlib.suppress(Exception):
                await _audit.record(
                    action="SUPPORT_AGENT_SESSION_REFUSED_BY_BUDGET",
                    user="support_agent",
                    payload={"reason": _why, "trigger_source": req.trigger_source},
                )
        return {
            "ok": False,
            "reason": "llm_budget_unavailable" if _unavailable else "llm_budget_cap_reached",
            "detail": _why,
        }

    repo = getattr(state, "agent_session_repo", None)
    if repo is None:
        raise HTTPException(503, "agent_session_repo not wired")

    mode = _current_mode(request)
    session_id = await repo.create(
        request_text=req.request_text,
        mode_at_start=mode,
        trigger_source=req.trigger_source,
        trigger_payload=req.trigger_payload,
    )

    # Buffer events for both the eventual DB write AND any future
    # WS broadcaster (P.41.B). For now, just append to a list.
    events_buffer: list[dict[str, Any]] = []

    async def on_event(evt: dict[str, Any]) -> None:
        events_buffer.append({**evt, "session_id": session_id})

    sess = AgentSession(
        anthropic_client=anthropic,
        system_prompt=system_prompt_tool_use(),
        request_text=req.request_text,
        session_id=session_id,
        audit_logger=getattr(state, "audit_logger", None),
        state=state,
        mode=mode,
        on_event=on_event,
        budget_check=budget_check_for(_es, feature="support_agent", governor=_governor),
    )

    async def _run_in_background() -> None:
        import structlog

        _log = structlog.get_logger("api.support")
        try:
            outcome = await sess.run()
        except Exception as e:
            try:
                await repo.finalize(
                    session_id,
                    status="could_not_fix",
                    summary=f"loop crashed: {e!s}"[:500],
                    tokens_in=0, tokens_out=0, cost_usd=0.0,
                    tool_calls_made=0, elapsed_s=0.0,
                    files_modified=[],
                    events=events_buffer,
                )
            except Exception as fe:  # noqa: BLE001
                _log.error(
                    "support.session_finalize_failed",
                    session_id=session_id,
                    err=f"{type(fe).__name__}: {fe}",
                )
            return

        try:
            await repo.finalize(
                session_id,
                status=outcome.status,
                summary=outcome.summary,
                tokens_in=outcome.tokens_in,
                tokens_out=outcome.tokens_out,
                cost_usd=outcome.cost_usd,
                tool_calls_made=outcome.tool_calls_made,
                elapsed_s=outcome.elapsed_s,
                files_modified=outcome.files_modified,
                events=events_buffer,
            )
        except Exception as e:  # noqa: BLE001
            # A failed finalize used to leave the session `active` forever.
            _log.warning(
                "support.session_finalize_err",
                session_id=session_id,
                status=outcome.status,
                err=f"{type(e).__name__}: {e}",
            )
            try:
                await asyncio.sleep(1.0)  # let a transient lock clear
                await repo.finalize(
                    session_id,
                    status="could_not_fix",
                    summary=(
                        f"session ended ({outcome.status}) but its result could not "
                        f"be saved: {type(e).__name__}"
                    )[:500],
                    tokens_in=outcome.tokens_in,
                    tokens_out=outcome.tokens_out,
                    cost_usd=outcome.cost_usd,
                    tool_calls_made=outcome.tool_calls_made,
                    elapsed_s=outcome.elapsed_s,
                    files_modified=outcome.files_modified,
                    events=events_buffer,
                )
            except Exception as fe:  # noqa: BLE001
                _log.error(
                    "support.session_finalize_failed",
                    session_id=session_id,
                    err=f"{type(fe).__name__}: {fe}",
                )

    asyncio.create_task(
        _run_in_background(), name=f"agent_session.{session_id}",
    )

    return {
        "ok": True,
        "session_id": session_id,
        "status": "started",
        "mode": mode,
    }


@router.get("/sessions")
async def list_sessions(request: Request, limit: int = 50) -> dict[str, Any]:
    repo = getattr(request.app.state, "agent_session_repo", None)
    if repo is None:
        return {"status": "no_repo", "items": []}
    rows = await repo.list_recent(limit=limit)
    # Drop the (large) events list from the list view
    for r in rows:
        r.pop("events", None)
    return {"status": "ok", "items": rows}


@router.get("/sessions/{session_id}")
async def get_session(session_id: int, request: Request) -> dict[str, Any]:
    repo = getattr(request.app.state, "agent_session_repo", None)
    if repo is None:
        raise HTTPException(503, "agent_session_repo not wired")
    row = await repo.get(int(session_id))
    if row is None:
        raise HTTPException(404, f"session {session_id} not found")
    return {"status": "ok", "session": row}


# ─────────────────────────────────────────────────────────────────
# P.41.A.3 — agent_inbox (auto-captured 5xx/404)
# ─────────────────────────────────────────────────────────────────


@router.get("/inbox")
async def list_inbox(
    request: Request,
    limit: int = 20,
    only_unconsumed: bool = True,
) -> dict[str, Any]:
    """Recent agent_inbox rows. By default returns only unconsumed
    rows (the operator's "fix candidates" feed)."""
    repo = getattr(request.app.state, "agent_inbox_repo", None)
    if repo is None:
        return {"status": "no_repo", "items": []}
    if only_unconsumed:
        rows = await repo.list_unconsumed(limit=limit)
    else:
        rows = await repo.list_recent(limit=limit)
    return {
        "status": "ok",
        "n_items": len(rows),
        "items": rows,
    }


class InboxConsumeRequest(BaseModel):
    by_session_id: int | None = None
    outcome: str = Field(default="dismissed", max_length=20)


@router.post("/inbox/{inbox_id}/consume")
async def consume_inbox(
    inbox_id: int, req: InboxConsumeRequest, request: Request,
) -> dict[str, Any]:
    """Mark an inbox row as consumed. Operator clicks this when:

      * starting an agent session for that row (outcome=fixed when
        the resulting session ends with status='fixed')
      * dismissing without fixing (outcome=dismissed)
    """
    repo = getattr(request.app.state, "agent_inbox_repo", None)
    if repo is None:
        raise HTTPException(503, "agent_inbox_repo not wired")
    try:
        await repo.mark_consumed(
            int(inbox_id),
            by_session_id=req.by_session_id,
            outcome=req.outcome,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "id": int(inbox_id), "outcome": req.outcome}
