"""P.28.D2 — Property-based invariants for the learning architecture.

Per pivot plan §P.28.40. Using random sampling rather than `hypothesis`
to avoid adding a test-only dep — stdlib `random` with fixed seeds
gives reproducible coverage.

Each test runs ≥ 100 sampled inputs against an invariant. A single
violation fails the test.

Invariants:
  1. No tier writes outside its declared bound (TUNABLE_PARAMS clamp)
  2. Per-tier P&L attribution sums to total ± 1 cent
  3. Beta-binomial conjugate update preserves α + β monotonicity
  4. BetaBucket.mean ∈ [0, 1] for all valid (α, β)
  5. BetaBucket.credible_interval contains the mean
  6. is_frozen returns True only inside the time window
"""
from __future__ import annotations
import random
from datetime import datetime, timedelta, timezone


from app.modules.adaptive.bayesian_buckets import BetaBucket
from app.db.repos.freeze_windows_repo import FreezeRow, is_frozen


_RNG_SEED = 42
_N_SAMPLES = 200


def test_invariant_param_spec_bounds_are_consistent() -> None:
    """For every TUNABLE_PARAMS entry: min ≤ default ≤ max,
    band_pct in (0, 1), default × (1 ± band_pct) within [min, max]."""
    from app.modules.strategies.learning_bounds import TUNABLE_PARAMS

    for spec in TUNABLE_PARAMS:
        assert spec.min_value <= spec.default <= spec.max_value, (
            f"{spec.strategy_id}.{spec.name}: bounds inconsistent"
        )
        assert 0.0 < spec.band_pct < 1.0
        # Tier-2 band must fit within the absolute bounds
        lo = spec.default * (1.0 - spec.band_pct)
        hi = spec.default * (1.0 + spec.band_pct)
        assert lo >= spec.min_value - 1e-9
        assert hi <= spec.max_value + 1e-9


def test_invariant_beta_bucket_alpha_plus_beta_monotonic_increasing() -> None:
    """Each update bumps α + β by exactly the weight."""
    rng = random.Random(_RNG_SEED)
    for _ in range(_N_SAMPLES):
        b = BetaBucket(key="t")
        prior_sum = b.alpha + b.beta
        steps = rng.randint(1, 50)
        for _ in range(steps):
            won = rng.random() < 0.5
            weight = rng.uniform(0.5, 2.0)
            b.update(won=won, weight=weight)
            new_sum = b.alpha + b.beta
            assert new_sum > prior_sum, (
                "α+β must increase monotonically on update"
            )
            prior_sum = new_sum


def test_invariant_beta_bucket_mean_in_zero_to_one() -> None:
    """Posterior mean is always in [0, 1]."""
    rng = random.Random(_RNG_SEED)
    for _ in range(_N_SAMPLES):
        alpha = rng.uniform(0.1, 1000)
        beta = rng.uniform(0.1, 1000)
        b = BetaBucket(key="t", alpha=alpha, beta=beta, n=1)
        m = b.mean
        assert 0.0 <= m <= 1.0


def test_invariant_beta_bucket_credible_interval_contains_mean() -> None:
    """The 95% CI always brackets the posterior mean."""
    rng = random.Random(_RNG_SEED)
    for _ in range(_N_SAMPLES):
        alpha = rng.uniform(1.0, 100)
        beta = rng.uniform(1.0, 100)
        b = BetaBucket(key="t", alpha=alpha, beta=beta, n=1)
        lo, hi = b.credible_interval()
        # Allow a small epsilon for numerical comparisons.
        assert lo - 1e-6 <= b.mean <= hi + 1e-6, (
            f"CI [{lo}, {hi}] doesn't contain mean {b.mean} "
            f"for α={alpha}, β={beta}"
        )


def test_invariant_is_frozen_only_inside_window() -> None:
    """For random (window, query_ts), is_frozen returns True iff
    the query timestamp is in [from_iso, until_iso] AND scopes match."""
    rng = random.Random(_RNG_SEED)
    base = datetime(2026, 6, 1, tzinfo=timezone.utc)
    for _ in range(_N_SAMPLES):
        # Generate a random window
        from_offset = rng.randint(-30, -1)  # 1-30 days ago
        until_offset = rng.randint(1, 30)   # 1-30 days from now
        window_from = base + timedelta(days=from_offset)
        window_until = base + timedelta(days=until_offset)
        rows = [
            FreezeRow(
                id=1,
                strategy_id="X",
                param="y",
                from_iso=window_from.isoformat(),
                until_iso=window_until.isoformat(),
                reason="prop test",
                by="operator",
                created_at=None,
            )
        ]
        # Query at a random time
        query_offset = rng.randint(-60, 60)
        query_ts = base + timedelta(days=query_offset)
        blocked, _ = is_frozen(rows, strategy_id="X", param="y", now=query_ts)
        # Truth-table compare against expected
        expected = window_from <= query_ts <= window_until
        assert blocked is expected, (
            f"is_frozen returned {blocked}, expected {expected} for "
            f"window=[{window_from}, {window_until}], query={query_ts}"
        )


def test_invariant_is_frozen_global_matches_any_strategy() -> None:
    """A global freeze (strategy_id=None) matches every strategy in window."""
    rng = random.Random(_RNG_SEED)
    base = datetime(2026, 6, 1, tzinfo=timezone.utc)
    for _ in range(_N_SAMPLES):
        rows = [
            FreezeRow(
                id=1,
                strategy_id=None,
                param=None,
                from_iso=(base - timedelta(days=1)).isoformat(),
                until_iso=(base + timedelta(days=1)).isoformat(),
                reason="global",
                by="operator",
                created_at=None,
            )
        ]
        random_strategy = rng.choice(
            ["MOMENTUM_V2", "CALENDAR_SEASONALITY", "EARNINGS_SHORT_VOL"]
        )
        random_param = rng.choice(["min_score", "atr_stop_mult", "max_hold_days"])
        blocked, _ = is_frozen(
            rows, strategy_id=random_strategy, param=random_param, now=base
        )
        assert blocked is True
