"""P.101 H — the pre-session checklist.

  GET  /api/ops/session-brief?refresh=false
  POST /api/ops/session-brief/acknowledge   body: {"session_date": "YYYY-MM-DD"}
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.modules.ops.session_brief import (
    ACK_KEY,
    ET,
    WATERMARK_KEY,
    brief_at,
    brief_enabled,
    build_session_brief,
)

router = APIRouter(prefix="/api/ops", tags=["ops"])


class AckIn(BaseModel):
    session_date: str


async def _es_get(state: Any, key: str) -> Any:
    es = getattr(state, "engine_state_repo", None)
    if es is None:
        return None
    try:
        return await es.get(key)
    except Exception:  # noqa: BLE001
        return None


# P.101 review S4 — the cache used to live for the whole ET day, so the card's
# 5-minute poll kept showing the 08:30 health, positions and kill state.
CACHE_MAX_AGE = timedelta(minutes=2)


def _stale(brief: dict[str, Any]) -> bool:
    try:
        at = datetime.fromisoformat(str(brief.get("generated_at")))
    except (TypeError, ValueError):
        return True
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    return datetime.now(UTC) - at > CACHE_MAX_AGE


@router.get("/session-brief")
async def session_brief(request: Request, refresh: bool = False) -> dict[str, Any]:
    state = request.app.state
    today = datetime.now(UTC).astimezone(ET).date().isoformat()
    brief = getattr(state, "session_brief_cache", None)
    if refresh or not isinstance(brief, dict) or brief.get("session_date") != today or _stale(brief):
        brief = await build_session_brief(state)
        state.session_brief_cache = brief
    ack = await _es_get(state, ACK_KEY)
    watermark = await _es_get(state, WATERMARK_KEY)
    return {
        "status": "ok",
        **brief,
        "acknowledged": ack if isinstance(ack, dict) and ack.get("session_date") == brief["session_date"] else None,
        "push": {
            "enabled": brief_enabled(),
            "at_et": brief_at().strftime("%H:%M"),
            "last": watermark if isinstance(watermark, dict) else None,
        },
    }


@router.post("/session-brief/acknowledge")
async def acknowledge(request: Request, body: AckIn) -> dict[str, Any]:
    state = request.app.state
    today = datetime.now(UTC).astimezone(ET).date().isoformat()
    if body.session_date != today:
        raise HTTPException(status_code=409, detail=f"That brief is for {body.session_date}; today is {today}.")
    es = getattr(state, "engine_state_repo", None)
    if es is None:
        raise HTTPException(status_code=503, detail="Engine state isn't available.")
    now = datetime.now(UTC).isoformat()
    record = {"session_date": today, "at": now, "by": "operator"}
    await es.set(ACK_KEY, record)
    audit = getattr(state, "audit_logger", None)
    if audit is not None:
        try:
            await audit.record(action="SESSION_BRIEF_ACKNOWLEDGED", user="operator",
                               payload={"session_date": today})
        except Exception:  # noqa: BLE001
            pass
    return {"status": "ok", "acknowledged": record}
