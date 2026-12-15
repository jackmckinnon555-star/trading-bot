"""Beta-binomial Bayesian buckets (P.28.B3).

Per pivot plan §P.27.4.2 / §P.28.B3 / §P.28.36.

Each bucket carries (α, β) parameters of a Beta distribution. Conjugate
update on every closed trade:
    win   → α += 1
    loss  → β += 1

Posterior moments:
    mean      = α / (α + β)
    variance  = αβ / [(α+β)² (α+β+1)]

Per-trade update is O(1), same as EWMA. Big win: confidence intervals
via the Beta distribution's inverse CDF.

Feature flag: `LEARNING_USE_BAYESIAN_BUCKETS=1`. When unset (default),
the legacy EWMA path runs unchanged. The Bayesian path can run in
shadow alongside EWMA for 30+ days before flipping default ON, so the
operator can compare per-bucket multipliers before committing.

THIS MODULE IS A FOUNDATION SHIP — it exposes the data model + helpers
+ an `/api/learning/bucket-cis` endpoint for visibility. Full
production wiring (replacing EWMA's `multiplier()` callsite) is gated
on shadow comparison + audited operator decision.
"""
from __future__ import annotations

import contextlib
import math
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

_STATE_KEY = "bayesian_buckets_state"


def _is_enabled() -> bool:
    """Feature flag — `LEARNING_USE_BAYESIAN_BUCKETS=1` opts in."""
    raw = os.environ.get("LEARNING_USE_BAYESIAN_BUCKETS", "0")
    return str(raw).strip() in {"1", "true", "True", "yes", "YES"}


@dataclass(slots=True)
class BetaBucket:
    """A single (sector × hour × regime × signal × score) bucket."""

    key: str
    alpha: float = 1.0   # uninformative prior
    beta: float = 1.0
    n: int = 0
    last_update_iso: str | None = None

    @property
    def mean(self) -> float:
        denom = self.alpha + self.beta
        return float(self.alpha / denom) if denom > 0 else 0.5

    @property
    def variance(self) -> float:
        s = self.alpha + self.beta
        if s <= 0:
            return 0.0
        return float(self.alpha * self.beta / (s * s * (s + 1.0)))

    def update(self, *, won: bool, weight: float = 1.0) -> None:
        if won:
            self.alpha += float(weight)
        else:
            self.beta += float(weight)
        self.n += 1
        self.last_update_iso = datetime.now(UTC).isoformat()

    def credible_interval(
        self, *, alpha: float = 0.05
    ) -> tuple[float, float]:
        """95% (default) credible interval via Beta inverse CDF.

        Implemented with stdlib + scipy fallback. When scipy isn't
        importable, falls back to the Wilson score interval as a
        proxy — slightly wider but qualitatively the same shape.
        """
        try:
            from scipy.stats import beta as _beta  # type: ignore[import-not-found]

            lo = float(_beta.ppf(alpha / 2.0, self.alpha, self.beta))
            hi = float(_beta.ppf(1.0 - alpha / 2.0, self.alpha, self.beta))
            return lo, hi
        except Exception:
            # Wilson score CI — symmetric with the (α-1)/(α+β-2) point estimate.
            n = max(1.0, self.alpha + self.beta - 2.0)
            p = float(self.alpha) / max(1.0, self.alpha + self.beta)
            z = 1.96  # 95%
            denom = 1.0 + (z * z) / n
            centre = (p + (z * z) / (2.0 * n)) / denom
            margin = (
                z * math.sqrt(p * (1.0 - p) / n + (z * z) / (4.0 * n * n))
            ) / denom
            return max(0.0, centre - margin), min(1.0, centre + margin)

    def to_dict(self) -> dict[str, Any]:
        lo, hi = self.credible_interval()
        return {
            "key": self.key,
            "alpha": self.alpha,
            "beta": self.beta,
            "n": self.n,
            "mean": self.mean,
            "variance": self.variance,
            "ci_low": lo,
            "ci_high": hi,
            "last_update_iso": self.last_update_iso,
        }


@dataclass(slots=True)
class BayesianBucketLearner:
    """Foundation Bayesian-bucket learner. Updates buckets on close,
    persists to engine_state. NOT (yet) used in production multiplier
    path — `AdaptiveLearner.multiplier` keeps the EWMA path until the
    30-day shadow comparison clears.
    """

    engine_state_repo: Any = None
    buckets: dict[str, BetaBucket] = field(default_factory=dict)

    async def restore(self) -> None:
        if self.engine_state_repo is None:
            return
        try:
            raw = await self.engine_state_repo.get(_STATE_KEY)
        except Exception:
            raw = None
        if not isinstance(raw, dict):
            return
        for key, payload in raw.items():
            if not isinstance(payload, dict):
                continue
            self.buckets[key] = BetaBucket(
                key=key,
                alpha=float(payload.get("alpha", 1.0)),
                beta=float(payload.get("beta", 1.0)),
                n=int(payload.get("n", 0)),
                last_update_iso=payload.get("last_update_iso"),
            )

    async def persist(self) -> None:
        if self.engine_state_repo is None:
            return
        with contextlib.suppress(Exception):
            await self.engine_state_repo.set(
                _STATE_KEY,
                {k: v.to_dict() for k, v in self.buckets.items()},
            )

    def update(self, *, key: str, won: bool, weight: float = 1.0) -> BetaBucket:
        b = self.buckets.get(key)
        if b is None:
            b = BetaBucket(key=key)
            self.buckets[key] = b
        b.update(won=won, weight=weight)
        return b

    def snapshot(self) -> list[dict[str, Any]]:
        return [b.to_dict() for b in self.buckets.values()]
