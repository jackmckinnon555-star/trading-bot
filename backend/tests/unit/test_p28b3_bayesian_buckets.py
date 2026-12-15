"""P.28.B3 — Bayesian buckets unit tests."""
from __future__ import annotations

import pytest

from app.modules.adaptive.bayesian_buckets import (
    BetaBucket,
    BayesianBucketLearner,
    _is_enabled,
)


class _FakeEngineState:
    def __init__(self):
        self.store: dict = {}

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value):
        self.store[key] = value


def test_uninformative_prior_mean_is_half() -> None:
    b = BetaBucket(key="test")
    assert b.alpha == 1.0
    assert b.beta == 1.0
    assert b.mean == pytest.approx(0.5)


def test_update_increments_alpha_on_win() -> None:
    b = BetaBucket(key="test")
    b.update(won=True)
    assert b.alpha == 2.0
    assert b.beta == 1.0
    assert b.n == 1


def test_update_increments_beta_on_loss() -> None:
    b = BetaBucket(key="test")
    b.update(won=False)
    assert b.alpha == 1.0
    assert b.beta == 2.0


def test_credible_interval_contains_mean() -> None:
    b = BetaBucket(key="test", alpha=10, beta=10, n=20)
    lo, hi = b.credible_interval()
    assert 0.0 <= lo <= b.mean <= hi <= 1.0


def test_credible_interval_narrows_with_more_data() -> None:
    sparse = BetaBucket(key="sparse", alpha=2, beta=2, n=4)
    rich = BetaBucket(key="rich", alpha=100, beta=100, n=200)
    s_lo, s_hi = sparse.credible_interval()
    r_lo, r_hi = rich.credible_interval()
    assert (r_hi - r_lo) < (s_hi - s_lo)


def test_variance_decreases_with_n() -> None:
    s = BetaBucket(key="s", alpha=2, beta=2, n=4)
    r = BetaBucket(key="r", alpha=100, beta=100, n=200)
    assert r.variance < s.variance


@pytest.mark.asyncio
async def test_learner_persist_and_restore_round_trip() -> None:
    fake = _FakeEngineState()
    a = BayesianBucketLearner(engine_state_repo=fake)
    a.update(key="bucket_x", won=True)
    a.update(key="bucket_x", won=True)
    a.update(key="bucket_y", won=False)
    await a.persist()

    b = BayesianBucketLearner(engine_state_repo=fake)
    await b.restore()
    assert "bucket_x" in b.buckets
    assert b.buckets["bucket_x"].alpha == 3.0
    assert b.buckets["bucket_y"].beta == 2.0


def test_to_dict_shape() -> None:
    b = BetaBucket(key="abc", alpha=5, beta=3, n=8)
    d = b.to_dict()
    for key in ("key", "alpha", "beta", "n", "mean", "variance", "ci_low", "ci_high"):
        assert key in d


def test_feature_flag_default_off(monkeypatch) -> None:
    monkeypatch.delenv("LEARNING_USE_BAYESIAN_BUCKETS", raising=False)
    assert _is_enabled() is False


def test_feature_flag_on_when_set(monkeypatch) -> None:
    monkeypatch.setenv("LEARNING_USE_BAYESIAN_BUCKETS", "1")
    assert _is_enabled() is True
