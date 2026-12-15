"""Federation API — Phase 0 (P.43).

Two endpoints for the solo-mode foundation:

  GET  /api/federation/status   — mode + instance_id + user_id.
  POST /api/federation/user-id  — set the operator's initials.

Phase 0 is solo-mode only: `mode` is always "solo" and `team_id` is
always null. The pairing wizard, team status, and live sync land
with the hub build (`~/.claude/plans/p44-federation-full.md`).
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.modules.federation import identity

router = APIRouter(prefix="/api/federation", tags=["federation"])


class SetUserIdBody(BaseModel):
    user_id: str


@router.get("/status")
async def federation_status(request: Request) -> dict[str, Any]:
    """Current federation identity. Solo mode in Phase 0 — behaviour
    is identical to a non-federated install."""
    engine_state_repo = getattr(request.app.state, "engine_state_repo", None)
    user_id = await identity.get_user_id(engine_state_repo)
    return {
        "mode": "solo",
        "instance_id": identity.get_instance_id(),
        "user_id": user_id,
        "team_id": None,
        "note": "Solo mode — team sync ships in a future release.",
    }


@router.post("/user-id")
async def set_user_id(body: SetUserIdBody, request: Request) -> dict[str, Any]:
    """Set the operator's initials (used to tag audit rows once
    federation is live; visible in Settings today)."""
    engine_state_repo = getattr(request.app.state, "engine_state_repo", None)
    stored = await identity.set_user_id(engine_state_repo, body.user_id)
    return {"ok": True, "user_id": stored}
