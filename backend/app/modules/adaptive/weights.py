"""Adaptive bucket weights.

EWMA-smoothed per-bucket multiplier with 30-day half-life decay. Buckets:
  - score range  (six buckets: <2.0, 2.0-3.0, 3.0-4.0, 4.0-5.0, 5.0-6.0, ≥6.0)
  - sector       (11 GICS)
  - hour         (09:30, 10:00, 10:30, ..., 15:30)
  - regime       (BULL/BEAR/CHOPPY/RISK_OFF)
  - signal_tag   (per-tag bucket)

Each bucket's weight is the EWMA of its trade outcomes (win=+1, loss=-1)
shrunk toward the global mean using Bayesian shrinkage when bucket n < 30.

Final per-trade weight multiplier = product of bucket weights, clipped to
[0.3, 2.0]. Human-overridden trades multiply final weight by 1.5×.
"""
from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass, field

HALF_LIFE_DAYS = 30.0
SHRINKAGE_FLOOR_N = 30
WEIGHT_FLOOR = 0.30
WEIGHT_CEILING = 2.00
HUMAN_OVERRIDE_BONUS = 1.5


def _half_life_alpha(half_life_days: float, dt_days: float) -> float:
    """EWMA alpha that decays each existing entry by 0.5 per half-life."""
    if half_life_days <= 0 or dt_days <= 0:
        return 1.0
    return 1.0 - 2.0 ** (-dt_days / half_life_days)


@dataclass(slots=True)
class BucketStat:
    n: int = 0
    mean: float = 0.0  # EWMA mean of trade outcomes
    last_update_days: float = 0.0  # cumulative time bucket has lived

    def update(self, outcome: float, *, dt_days: float = 1.0) -> None:
        alpha = _half_life_alpha(HALF_LIFE_DAYS, dt_days)
        if self.n == 0:
            self.mean = outcome
        else:
            self.mean = (1.0 - alpha) * self.mean + alpha * outcome
        self.n += 1
        self.last_update_days += dt_days


def shrunk_weight(bucket_mean: float, bucket_n: int, global_mean: float) -> float:
    """Bayesian shrinkage toward global_mean when bucket is small."""
    if bucket_n <= 0:
        return 1.0
    weight = max(0.0, min(1.0, bucket_n / SHRINKAGE_FLOOR_N))
    blended = weight * bucket_mean + (1.0 - weight) * global_mean
    # Map outcome [-1, +1] → multiplier [0.3, 2.0] linearly:
    #   blended = -1 → 0.30
    #   blended =  0 → 1.00
    #   blended = +1 → 2.00
    if blended >= 0:
        m = 1.0 + (WEIGHT_CEILING - 1.0) * blended
    else:
        m = 1.0 + (1.0 - WEIGHT_FLOOR) * blended
    return max(WEIGHT_FLOOR, min(WEIGHT_CEILING, m))


@dataclass
class AdaptiveWeights:
    score: dict[str, BucketStat] = field(default_factory=dict)
    sector: dict[str, BucketStat] = field(default_factory=dict)
    hour: dict[str, BucketStat] = field(default_factory=dict)
    regime: dict[str, BucketStat] = field(default_factory=dict)
    tag: dict[str, BucketStat] = field(default_factory=dict)
    global_mean: float = 0.0
    n_trades: int = 0

    @staticmethod
    def score_bucket(score: float) -> str:
        if score < 2.0:
            return "<2.0"
        if score < 3.0:
            return "2.0-3.0"
        if score < 4.0:
            return "3.0-4.0"
        if score < 5.0:
            return "4.0-5.0"
        if score < 6.0:
            return "5.0-6.0"
        return ">=6.0"

    @staticmethod
    def hour_bucket(hour_minute: str) -> str:
        return hour_minute  # "09:30"

    def update_from_trade(
        self,
        *,
        score: float,
        sector: str,
        hour_minute: str,
        regime: str,
        tags: Iterable[str],
        outcome: float,            # +1 win, -1 loss
        human_override: bool = False,
        dt_days: float = 1.0,
    ) -> None:
        # Bonus for overridden trades — they should weigh more.
        eff_dt = dt_days * (HUMAN_OVERRIDE_BONUS if human_override else 1.0)
        self._upsert(self.score, self.score_bucket(score), outcome, eff_dt)
        self._upsert(self.sector, sector, outcome, eff_dt)
        self._upsert(self.hour, self.hour_bucket(hour_minute), outcome, eff_dt)
        self._upsert(self.regime, regime, outcome, eff_dt)
        for t in tags:
            self._upsert(self.tag, t, outcome, eff_dt)

        # Update global EWMA.
        alpha = _half_life_alpha(HALF_LIFE_DAYS, eff_dt)
        if self.n_trades == 0:
            self.global_mean = outcome
        else:
            self.global_mean = (1.0 - alpha) * self.global_mean + alpha * outcome
        self.n_trades += 1

    @staticmethod
    def _upsert(d: dict[str, BucketStat], key: str, outcome: float, dt_days: float) -> None:
        bs = d.get(key)
        if bs is None:
            bs = BucketStat()
            d[key] = bs
        bs.update(outcome, dt_days=dt_days)

    def multiplier_for(
        self,
        *,
        score: float,
        sector: str,
        hour_minute: str,
        regime: str,
        tags: Iterable[str],
    ) -> float:
        m = 1.0
        m *= self._w(self.score, self.score_bucket(score))
        m *= self._w(self.sector, sector)
        m *= self._w(self.hour, self.hour_bucket(hour_minute))
        m *= self._w(self.regime, regime)
        for t in tags:
            m *= self._w(self.tag, t)
        # Clip composite.
        return max(WEIGHT_FLOOR, min(WEIGHT_CEILING, m))

    def _w(self, d: dict[str, BucketStat], key: str) -> float:
        bs = d.get(key)
        if bs is None:
            return 1.0
        return shrunk_weight(bs.mean, bs.n, self.global_mean)

    def to_json(self) -> dict:
        def dump(d: dict[str, BucketStat]) -> dict:
            return {k: {"n": v.n, "mean": v.mean, "lud": v.last_update_days} for k, v in d.items()}

        return {
            "score": dump(self.score),
            "sector": dump(self.sector),
            "hour": dump(self.hour),
            "regime": dump(self.regime),
            "tag": dump(self.tag),
            "global_mean": self.global_mean,
            "n_trades": self.n_trades,
        }

    @classmethod
    def from_json(cls, payload: dict) -> AdaptiveWeights:
        def load(raw: dict) -> dict[str, BucketStat]:
            out: dict[str, BucketStat] = {}
            for k, v in (raw or {}).items():
                bs = BucketStat()
                bs.n = int(v.get("n", 0))
                bs.mean = float(v.get("mean", 0.0))
                bs.last_update_days = float(v.get("lud", 0.0))
                out[k] = bs
            return out
        inst = cls()
        inst.score = load(payload.get("score", {}))
        inst.sector = load(payload.get("sector", {}))
        inst.hour = load(payload.get("hour", {}))
        inst.regime = load(payload.get("regime", {}))
        inst.tag = load(payload.get("tag", {}))
        inst.global_mean = float(payload.get("global_mean", 0.0))
        inst.n_trades = int(payload.get("n_trades", 0))
        return inst

    @classmethod
    def from_overrides(cls, **_kwargs) -> AdaptiveWeights:
        """Frozen instance used by the simulator (no in-place updates)."""
        return cls()


# ────────────── Math helpers exposed for unit tests ──────────────

def _exposed_alpha(half_life_days: float, dt_days: float) -> float:
    return _half_life_alpha(half_life_days, dt_days)


_ = math  # keep math import marked used
