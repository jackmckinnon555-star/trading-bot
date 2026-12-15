"""P.92 — /api/incidents: the app's memory of its own failures + the
repair tickets drafted from recurring ones.

Read surfaces are plain lists; the two writes (resolve, dismiss) are
audited. The LLM draft endpoint is OPERATOR-TRIGGERED and answers 503
without an Anthropic key — the deterministic ticket is the deliverable,
the LLM draft is an optional extra that never runs on its own.
"""
from __future__ import annotations

import contextlib
from typing import Any

import structlog
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.modules.ops import repair_tickets

log = structlog.get_logger("api.incidents")

router = APIRouter(prefix="/api/incidents", tags=["incidents"])


def _repo(request: Request):
    return getattr(request.app.state, "incident_repo", None)


def _row_out(row: Any) -> dict[str, Any]:
    return {
        "id": row.id,
        "fingerprint": row.fingerprint,
        "action": row.action,
        "severity": row.severity,
        "first_seen": (
            row.first_seen.isoformat() if row.first_seen is not None else None
        ),
        "last_seen": (
            row.last_seen.isoformat() if row.last_seen is not None else None
        ),
        "count": row.count,
        "status": row.status,
        "last_payload": row.last_payload_json,
        "resolution_note": row.resolution_note,
        "resolved_at": (
            row.resolved_at.isoformat() if row.resolved_at is not None else None
        ),
        "resolved_by": row.resolved_by,
    }


@router.get("")
async def list_incidents(
    request: Request, status: str | None = None, limit: int = 100
) -> dict[str, Any]:
    repo = _repo(request)
    if repo is None:
        raise HTTPException(status_code=503, detail="incident ledger not wired")
    if status is not None and status.upper() not in ("OPEN", "RESOLVED"):
        raise HTTPException(status_code=400, detail="status must be OPEN or RESOLVED")
    rows = await repo.list_recent(status=status, limit=limit)
    return {
        "status": "ok",
        "incidents": [_row_out(r) for r in rows],
        "open_count": await repo.open_count(),
    }


class ResolveIn(BaseModel):
    note: str = Field(min_length=1, max_length=2000)


@router.post("/{incident_id}/resolve")
async def resolve_incident(
    incident_id: int, body: ResolveIn, request: Request
) -> dict[str, Any]:
    repo = _repo(request)
    if repo is None:
        raise HTTPException(status_code=503, detail="incident ledger not wired")
    ok = await repo.resolve(incident_id, note=body.note, by="operator")
    if not ok:
        raise HTTPException(status_code=404, detail="incident not found")
    # P.92 diff review — refresh the health badge's cached count now, not
    # at the next 10-minute ops tick.
    with contextlib.suppress(Exception):
        request.app.state.open_incidents = await repo.open_count()
    al = getattr(request.app.state, "audit_logger", None)
    if al is not None:
        with contextlib.suppress(Exception):
            await al.record(
                action="INCIDENT_RESOLVED",
                user="operator",
                payload={"incident_id": incident_id, "note": body.note},
            )
    return {"ok": True, "incident_id": incident_id}


@router.get("/tickets")
async def list_repair_tickets(request: Request) -> dict[str, Any]:
    tickets = await repair_tickets.list_tickets(request.app.state)
    return {
        "status": "ok",
        "tickets": tickets,
        "open_count": sum(1 for t in tickets if t.get("status") == "OPEN"),
        "rule": {
            "min_count": repair_tickets.min_count(),
            "window_days": repair_tickets.window_days(),
        },
    }


class DismissIn(BaseModel):
    note: str | None = Field(default=None, max_length=2000)


@router.post("/tickets/{fingerprint}/dismiss")
async def dismiss_repair_ticket(
    fingerprint: str, body: DismissIn, request: Request
) -> dict[str, Any]:
    ok = await repair_tickets.dismiss_ticket(
        request.app.state, fingerprint, note=body.note
    )
    if not ok:
        raise HTTPException(status_code=404, detail="ticket not found")
    al = getattr(request.app.state, "audit_logger", None)
    if al is not None:
        with contextlib.suppress(Exception):
            await al.record(
                action="REPAIR_TICKET_DISMISSED",
                user="operator",
                payload={"fingerprint": fingerprint, "note": body.note},
            )
    return {"ok": True, "fingerprint": fingerprint}


@router.post("/tickets/{fingerprint}/draft")
async def draft_llm_patch(fingerprint: str, request: Request) -> dict[str, Any]:
    """Operator-triggered LLM patch draft. Keyless installs get an honest
    503; the deterministic ticket already carries the diagnosis."""
    anthropic = getattr(request.app.state, "anthropic", None)
    if anthropic is None or not getattr(anthropic, "available", False):
        raise HTTPException(
            status_code=503,
            detail=(
                "LLM drafting needs an Anthropic key (Settings → "
                "Credentials). The ticket's deterministic diagnosis does "
                "not — start there."
            ),
        )
    # The support-agent entry point is the existing human-approved patch
    # flow; drafting from a ticket is a follow-up once that entry is
    # confirmed suitable (P.92 plan: ship deterministic tickets first).
    raise HTTPException(
        status_code=501,
        detail=(
            "LLM ticket drafting is not wired yet — use the support agent "
            "directly with the ticket's diagnosis."
        ),
    )
