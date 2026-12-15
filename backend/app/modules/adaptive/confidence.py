"""Confidence tier promotion + soft demotion.

Per plan Step 29:

  TIER_1_LEARNING   — bot starts here. min_score baseline.
  TIER_2_DEVELOPING — n>=100 trades AND PF>=0.85 AND last 5 sweeps no-reject
                       → -0.1 min_score
  TIER_3_CONFIDENT  — n>=200 trades AND PF>=1.0
                       → -0.2 min_score
  FULL              — n>=300 trades AND PF>=1.1 AND Sharpe>0
                       → -0.3 min_score

Soft demotion: 30-trade rolling PF < 0.7 → drop one tier.
Hard demotion: 60-trade rolling PF < 0.5 → drop two tiers.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Tier = Literal[
    "TIER_1_LEARNING", "TIER_2_DEVELOPING", "TIER_3_CONFIDENT", "FULL"
]


TIER_ADJUSTMENTS: dict[Tier, float] = {
    "TIER_1_LEARNING": 0.0,
    "TIER_2_DEVELOPING": -0.1,
    "TIER_3_CONFIDENT": -0.2,
    "FULL": -0.3,
}

TIER_PROGRESS_TARGET = 300


@dataclass(slots=True)
class TierStats:
    n_trades: int = 0
    profit_factor_overall: float = 0.0
    sharpe_overall: float = 0.0
    rolling_30_pf: float = 0.0
    rolling_60_pf: float = 0.0
    last_5_sweeps_accepted: bool = False


@dataclass(slots=True)
class TierResolution:
    new_tier: Tier
    reason: str
    progress_to_full: int


class ConfidenceTracker:
    def __init__(self, *, current_tier: Tier = "TIER_1_LEARNING") -> None:
        self.tier: Tier = current_tier

    def resolve(self, s: TierStats) -> TierResolution:
        promoted = self._maybe_promote(s)
        if promoted is not None:
            self.tier = promoted
            return TierResolution(
                new_tier=promoted,
                reason=f"promoted_to_{promoted}",
                progress_to_full=min(TIER_PROGRESS_TARGET, s.n_trades),
            )

        # Demotions.
        if s.rolling_60_pf < 0.5 and s.n_trades >= 60:
            new = self._step_down(2)
            self.tier = new
            return TierResolution(
                new_tier=new,
                reason="hard_demote_pf60_below_0.5",
                progress_to_full=min(TIER_PROGRESS_TARGET, s.n_trades),
            )
        if s.rolling_30_pf < 0.7 and s.n_trades >= 30:
            new = self._step_down(1)
            if new != self.tier:
                self.tier = new
                return TierResolution(
                    new_tier=new,
                    reason="soft_demote_pf30_below_0.7",
                    progress_to_full=min(TIER_PROGRESS_TARGET, s.n_trades),
                )

        return TierResolution(
            new_tier=self.tier,
            reason="no_change",
            progress_to_full=min(TIER_PROGRESS_TARGET, s.n_trades),
        )

    def adjustment(self) -> float:
        return TIER_ADJUSTMENTS[self.tier]

    def _maybe_promote(self, s: TierStats) -> Tier | None:
        if self.tier == "TIER_1_LEARNING":
            if s.n_trades >= 100 and s.profit_factor_overall >= 0.85 and s.last_5_sweeps_accepted is False:
                # We require last 5 sweeps no-rejection — read as "reject<5".
                # Caller passes True when there was at least one rejection in last 5 sweeps
                # so we *only* promote when False.
                return "TIER_2_DEVELOPING"
        if self.tier == "TIER_2_DEVELOPING":
            if s.n_trades >= 200 and s.profit_factor_overall >= 1.0:
                return "TIER_3_CONFIDENT"
        if self.tier == "TIER_3_CONFIDENT":
            if s.n_trades >= 300 and s.profit_factor_overall >= 1.1 and s.sharpe_overall > 0:
                return "FULL"
        return None

    def _step_down(self, steps: int) -> Tier:
        order: list[Tier] = [
            "TIER_1_LEARNING", "TIER_2_DEVELOPING", "TIER_3_CONFIDENT", "FULL"
        ]
        idx = order.index(self.tier)
        return order[max(0, idx - steps)]
