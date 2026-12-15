"""Training & Feedback API — supports the right-rail panel + the Step 35
override-capture flow.
"""
from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

router = APIRouter(prefix="/api/training", tags=["training"])


class TrainingState(BaseModel):
    trades_today: int
    trades_total: int
    bot_only_win_rate: float
    with_override_win_rate: float
    override_breakdown: dict[str, int]
    tier: str
    progress_to_full: int


# Placeholder until AdaptiveLearner state is wired into app.state.
DEFAULT_TRAINING = TrainingState(
    trades_today=0,
    trades_total=0,
    bot_only_win_rate=0.0,
    with_override_win_rate=0.0,
    override_breakdown={
        "HUMAN_SELL": 0,
        "TARGET_ADJUST": 0,
        "STOP_ADJUST": 0,
        "MANUAL_ENTRY": 0,
    },
    tier="TIER_1_LEARNING",
    progress_to_full=0,
)


@router.get("/state", response_model=TrainingState)
async def state() -> TrainingState:
    return DEFAULT_TRAINING
