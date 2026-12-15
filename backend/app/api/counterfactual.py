"""Counterfactual fork API (P.28.B2).

Operator-facing read of recorded fork verdicts. Forks are opened by
the HITL pending-review path when a Tier-4 proposal arrives, advanced
by the periodic collapse loop, and surfaced here for the dashboard's
"what would the rejected proposals have done?" view.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

router = APIRouter(prefix="/api/counterfactual", tags=["counterfactual"])


@router.get("/forks")
async def list_forks(request: Request, limit: int = 50) -> dict[str, Any]:
    """Recent fork records, newest first. Includes both active
    (ts_collapsed=None) and collapsed forks."""
    repo = getattr(request.app.state, "counterfactual_fork_repo", None)
    if repo is None:
        return {"status": "no_repo", "items": []}
    rows = await repo.list_recent(limit=limit)
    return {
        "status": "ok",
        "items": [r.to_dict() for r in rows],
    }


@router.get("/forks/{review_id}")
async def get_fork_for_review(
    review_id: int, request: Request
) -> dict[str, Any]:
    """All forks associated with a particular pending_review row."""
    repo = getattr(request.app.state, "counterfactual_fork_repo", None)
    if repo is None:
        return {"status": "no_repo", "items": []}
    rows = await repo.list_by_review(review_id)
    return {
        "status": "ok",
        "review_id": review_id,
        "items": [r.to_dict() for r in rows],
    }
