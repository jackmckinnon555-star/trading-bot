"""Optimizer API — read-only state endpoints for the right-rail panel.

Plan §6 endpoint group "Optimizer":
  GET  /api/optimizer/state
  GET  /api/optimizer/runs
  GET  /api/optimizer/params-history
  POST /api/optimizer/run        (returns {"queued": true, "run_id": N})
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from app.db.models import OptimizerRunModel
from app.deps import get_db

router = APIRouter(prefix="/api/optimizer", tags=["optimizer"])


class OptimizerCombo(BaseModel):
    atr_stop_mult: float
    atr_target_mult: float
    hold_mult: float
    min_score: float


class OptimizerState(BaseModel):
    current_combo: OptimizerCombo
    consecutive_rejections: int
    last_run_at: str | None
    best_fitness: float | None


# In-memory placeholder until BotEngine is wired into app.state (Step 17 lifespan).
DEFAULT_STATE = OptimizerState(
    current_combo=OptimizerCombo(
        atr_stop_mult=2.0,
        atr_target_mult=4.0,
        hold_mult=2.0,
        min_score=1.5,
    ),
    consecutive_rejections=0,
    last_run_at=None,
    best_fitness=None,
)


@router.get("/state", response_model=OptimizerState)
async def state() -> OptimizerState:
    return DEFAULT_STATE


@router.get("/runs")
async def list_runs(
    db=Depends(get_db),
    limit: int = 20,
) -> list[dict[str, Any]]:
    async with db.session() as s:
        r = await s.execute(
            select(OptimizerRunModel)
            .order_by(OptimizerRunModel.started_at.desc())
            .limit(limit)
        )
        rows = r.scalars().all()
        return [
            {
                "id": row.id,
                "started_at": row.started_at.isoformat() if row.started_at else None,
                "finished_at": row.finished_at.isoformat() if row.finished_at else None,
                "best_fitness": row.best_fitness,
                "current_fitness": row.current_fitness,
                "accepted": bool(row.accepted) if row.accepted is not None else None,
                "rejection_index": row.rejection_index,
            }
            for row in rows
        ]


@router.post("/run")
async def queue_run() -> dict[str, Any]:
    # P.101 C6 — this acked {"queued": true} for a sweep that was never
    # queued (no runner is wired). Refuse honestly instead.
    raise HTTPException(
        status_code=501,
        detail="Manual optimizer sweeps are not available in this build.",
    )
