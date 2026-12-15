"""AdaptiveLearner — orchestrator that ties bucket weights + IC tracker
together, persisting state to engine_state.

Called from the engine on every trade close (`on_trade_close(trade)`) and
once per day for IC snapshots.
"""
from __future__ import annotations

import structlog

from app.modules.adaptive.ic_tracker import IcTracker
from app.modules.adaptive.weights import AdaptiveWeights

log = structlog.get_logger("adaptive.learner")

# P.70.A — sizing-influence safety rails. The learned context multiplier only
# influences live position size once there's enough REAL data to trust it, and
# is clamped to a tight band (the internal weights clip is a looser [0.3, 2.0]).
# Defensive by construction: thin data can never swing live sizing — the
# multiplier is a strict no-op (1.0) until SAFE_MULT_MIN_OBS observations exist.
SAFE_MULT_MIN_OBS = 100
SAFE_MULT_LO = 0.5
SAFE_MULT_HI = 1.5


class AdaptiveLearner:
    def __init__(self, *, engine_state_repo=None, factor_ic_repo=None):
        self.weights = AdaptiveWeights()
        self.ic = IcTracker()
        self.engine_state_repo = engine_state_repo
        self.factor_ic_repo = factor_ic_repo

    async def restore(self) -> None:
        if self.engine_state_repo is None:
            return
        try:
            w = await self.engine_state_repo.get("adaptive_weights")
            if isinstance(w, dict):
                self.weights = AdaptiveWeights.from_json(w)
        except Exception:
            pass
        try:
            i = await self.engine_state_repo.get("ic_tracker_state")
            if isinstance(i, dict):
                self.ic = IcTracker.from_json(i)
        except Exception:
            pass

    async def persist(self) -> None:
        if self.engine_state_repo is None:
            return
        try:
            await self.engine_state_repo.set("adaptive_weights", self.weights.to_json())
            await self.engine_state_repo.set("ic_tracker_state", self.ic.to_json())
        except Exception as e:
            log.warning("adaptive.persist_err", err=str(e))

    def on_trade_close(
        self,
        *,
        score: float,
        sector: str,
        hour_minute: str,
        regime: str,
        tags: list[str],
        pnl: float,
        per_factor_z: dict[str, float],
        human_override: bool,
    ) -> None:
        outcome = 1.0 if pnl > 0 else (-1.0 if pnl < 0 else 0.0)
        self.weights.update_from_trade(
            score=score,
            sector=sector,
            hour_minute=hour_minute,
            regime=regime,
            tags=tags,
            outcome=outcome,
            human_override=human_override,
        )
        self.ic.add_trade_obs(per_factor_z=per_factor_z, pnl=pnl)

    def multiplier(
        self,
        *,
        score: float,
        sector: str,
        hour_minute: str,
        regime: str,
        tags: list[str],
    ) -> float:
        return self.weights.multiplier_for(
            score=score,
            sector=sector,
            hour_minute=hour_minute,
            regime=regime,
            tags=tags,
        )

    def safe_multiplier(
        self,
        *,
        score: float,
        sector: str,
        hour_minute: str,
        regime: str,
        tags: list[str],
        min_obs: int = SAFE_MULT_MIN_OBS,
        lo: float = SAFE_MULT_LO,
        hi: float = SAFE_MULT_HI,
    ) -> float:
        """P.70.A — a SIZING multiplier from the learned context buckets, but
        DORMANT until >= ``min_obs`` real trades have been observed (so thin
        data can't swing live sizing) and clamped to a tight ``[lo, hi]`` band
        (vs the internal weights clip of [0.30, 2.00]). Defensive by
        construction: returns 1.0 (a strict no-op) until there is enough data
        to trust, and on any error. The live PROVEN strategies (PAIRS ~28 /
        ORB ~31 closed trades) sit well below the 100-obs gate, so this is a
        no-op today — it only begins to act once the loop has accumulated a
        genuine realized record per context bucket."""
        try:
            if int(getattr(self.weights, "n_trades", 0)) < int(min_obs):
                return 1.0
            m = self.weights.multiplier_for(
                score=score,
                sector=sector,
                hour_minute=hour_minute,
                regime=regime,
                tags=tags,
            )
            return max(float(lo), min(float(hi), float(m)))
        except Exception:
            return 1.0

    async def daily_snapshot(self) -> None:
        if self.factor_ic_repo is None:
            return
        rows = self.ic.snapshot()
        try:
            await self.factor_ic_repo.bulk_insert(rows)
        except Exception as e:
            log.warning("adaptive.snapshot_err", err=str(e))
