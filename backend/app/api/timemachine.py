"""Time-machine API (P.27.A).

  GET /api/timemachine/snapshot?ts=2026-04-29T14:30:00Z
      → snapshot of bot state at-or-before `ts`, plus an overlay of
        audit rows in the (snapshot_ts, ts] window.

  GET /api/timemachine/diff?from=...&to=...
      → audit rows + engine_state delta between two timestamps. Lets
        the operator answer "what changed yesterday?" with one call.

  GET /api/timemachine/list?limit=20&kind=full
      → recent snapshots (for a UI date-picker).

  POST /api/timemachine/capture
      → operator-triggered immediate snapshot. Audit-logged.

The endpoints are read-mostly; the only writer is `capture` which is
operator-only. Per pivot plan §P.27.5.
"""
from __future__ import annotations

import contextlib
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request

router = APIRouter(prefix="/api/timemachine", tags=["timemachine"])


def _parse_ts(ts: str) -> datetime:
    """Tolerant ISO parser. Accepts trailing Z."""
    s = (ts or "").strip()
    if not s:
        raise HTTPException(status_code=400, detail="ts is required")
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        raise HTTPException(
            status_code=400, detail=f"invalid ISO timestamp: {ts!r}"
        )
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


def _machine(request: Request):
    return getattr(request.app.state, "time_machine", None)


def _snapshot_repo(request: Request):
    return getattr(request.app.state, "snapshot_repo", None)


@router.get("/snapshot")
async def snapshot(request: Request, ts: str) -> dict[str, Any]:
    machine = _machine(request)
    if machine is None:
        raise HTTPException(status_code=503, detail="time_machine not wired")
    target = _parse_ts(ts)
    return await machine.snapshot_at(target)


@router.get("/diff")
async def diff(
    request: Request,
    from_: str = "",
    to: str = "",
) -> dict[str, Any]:
    machine = _machine(request)
    if machine is None:
        raise HTTPException(status_code=503, detail="time_machine not wired")
    # FastAPI doesn't allow "from" as a parameter name (Python keyword);
    # we accept it via query alias below + fall back to `from_`.
    from_param = from_ or ""
    if not from_param:
        # Allow either ?from= (Python alias) or accept request.query.
        from_param = request.query_params.get("from", "") or ""
    if not from_param or not to:
        raise HTTPException(
            status_code=400, detail="from and to are required"
        )
    return await machine.diff(
        ts_from=_parse_ts(from_param),
        ts_to=_parse_ts(to),
    )


@router.get("/list")
async def list_snapshots(
    request: Request,
    kind: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    repo = _snapshot_repo(request)
    if repo is None:
        return {"status": "no_db", "items": []}
    rows = await repo.list_recent(kind=kind, limit=max(1, min(500, limit)))
    return {
        "status": "ok",
        "items": [
            {
                "id": int(r.id),
                "ts": r.ts.isoformat() if r.ts else None,
                "kind": r.kind,
                "source": r.source,
            }
            for r in rows
        ],
    }


@router.post("/capture")
async def capture(request: Request) -> dict[str, Any]:
    """Force-capture a snapshot now (operator action). Audit-logged."""
    writer = getattr(request.app.state, "snapshot_writer", None)
    if writer is None:
        raise HTTPException(
            status_code=503, detail="snapshot_writer not wired"
        )
    snap_id = await writer.capture(source="manual")
    audit = getattr(request.app.state, "audit_logger", None)
    if audit is not None and snap_id is not None:
        with contextlib.suppress(Exception):
            await audit.record(
                action="LEARNING_SNAPSHOT_CAPTURED",
                user="operator",
                payload={"id": snap_id, "source": "manual"},
            )
    return {"ok": True, "id": snap_id}
