"""P.70.A — the alpha-learning loop is no longer decorative.

Before P.70.A, ``AdaptiveLearner.on_trade_close`` had ZERO callers, so the
adaptive context weights never accumulated (``n_trades`` stayed 0 forever) and
the sizing never adapted. P.70.A wires the orchestrator's central trade-close
fan-out into the learner and folds a DORMANT-until-100-trades, clamped sizing
multiplier into ``risk_mult``.

These tests prove:
  1. a closed trade accumulates into the learner (n_trades increments + IC obs);
  2. the sizing multiplier is a strict no-op (1.0) until >= 100 real trades, then
     clamped to [0.5, 1.5] (tighter than the internal [0.30, 2.00] weight clip);
  3. the orchestrator close-hook forwards the trade's context + persists, and is
     a safe no-op when no learner is attached or pnl is missing.
"""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.modules.adaptive.learner import (
    SAFE_MULT_HI,
    SAFE_MULT_LO,
    SAFE_MULT_MIN_OBS,
    AdaptiveLearner,
)
from app.modules.strategies.orchestrator import StrategyOrchestrator


# ── learner-level: accumulation + safe_multiplier gate/clamp ───────────────


def _learner() -> AdaptiveLearner:
    # No repos → restore/persist are no-ops; pure in-memory accumulation.
    return AdaptiveLearner(engine_state_repo=None, factor_ic_repo=None)


def _close(learner: AdaptiveLearner, pnl: float) -> None:
    learner.on_trade_close(
        score=2.65,
        sector="UNKNOWN",
        hour_minute="10:30",
        regime="BULL",
        tags=["strat:PAIRS_STAT_ARB"],
        pnl=pnl,
        per_factor_z={},
        human_override=False,
    )


def test_on_trade_close_accumulates():
    learner = _learner()
    assert learner.weights.n_trades == 0
    for _ in range(5):
        _close(learner, pnl=12.0)
    assert learner.weights.n_trades == 5
    # The winning context now has a per-bucket record (regime/hour/score/tag).
    assert "BULL" in learner.weights.regime
    assert learner.weights.regime["BULL"].n == 5


def _safe_mult(learner: AdaptiveLearner) -> float:
    return learner.safe_multiplier(
        score=2.65,
        sector="UNKNOWN",
        hour_minute="10:30",
        regime="BULL",
        tags=["strat:PAIRS_STAT_ARB"],
    )


def test_safe_multiplier_dormant_until_min_obs():
    """A strongly-winning context with < MIN_OBS trades is STILL a no-op (1.0)
    — the gate, not empty buckets, is what makes it dormant: the raw weight
    multiplier is already off-neutral here."""
    learner = _learner()
    for _ in range(SAFE_MULT_MIN_OBS - 40):  # 60 wins → strong bucket, < 100
        _close(learner, pnl=10.0)
    assert learner.weights.n_trades == SAFE_MULT_MIN_OBS - 40
    # The raw (ungated, unclamped) multiplier IS off-neutral...
    assert learner.multiplier(
        score=2.65, sector="UNKNOWN", hour_minute="10:30",
        regime="BULL", tags=["strat:PAIRS_STAT_ARB"],
    ) > 1.0
    # ...but safe_multiplier is a strict no-op until the gate opens.
    assert _safe_mult(learner) == 1.0


def test_safe_multiplier_clamped_up_after_min_obs():
    learner = _learner()
    for _ in range(SAFE_MULT_MIN_OBS):  # 100 wins → opens the gate
        _close(learner, pnl=10.0)
    m = _safe_mult(learner)
    assert m > 1.0  # a winning context up-weights
    assert m <= SAFE_MULT_HI  # ...but clamped to the tight band, not 2.0


def test_safe_multiplier_clamped_down_after_min_obs():
    learner = _learner()
    for _ in range(SAFE_MULT_MIN_OBS):  # 100 losses → opens the gate
        _close(learner, pnl=-10.0)
    m = _safe_mult(learner)
    assert m < 1.0  # a losing context down-weights
    assert m >= SAFE_MULT_LO  # ...but clamped to 0.5, not 0.30


def test_safe_multiplier_never_below_or_above_band():
    learner = _learner()
    for _ in range(SAFE_MULT_MIN_OBS + 50):
        _close(learner, pnl=-50.0)
    assert SAFE_MULT_LO <= _safe_mult(learner) <= SAFE_MULT_HI


# ── orchestrator close-hook wiring (_adaptive_learn_from_close) ─────────────


class _FakeLearner:
    def __init__(self):
        self.closes: list[dict] = []
        self.persists = 0

    def on_trade_close(self, **kw):
        self.closes.append(kw)

    async def persist(self):
        self.persists += 1


def _trade(**over):
    base = dict(
        id=1,
        pnl=42.5,
        entry_time=datetime(2026, 6, 30, 14, 5, tzinfo=timezone.utc),
        signal_score=3.1,
        signal_tags=["strat:ORB_BREAKOUT"],
        regime="BULL",
        regime_at_entry="BULL",
    )
    base.update(over)
    return SimpleNamespace(**base)


@pytest.mark.asyncio
async def test_close_hook_forwards_context_and_persists():
    learner = _FakeLearner()
    # P.98 review2 [K3] — forwarding the trade's regime is the ENFORCED-mode
    # contract; measure-only accrues UNKNOWN (pinned in test_p98_review2_sizing).
    self = SimpleNamespace(adaptive_learner=learner, regime_enforce_gates=True)
    await StrategyOrchestrator._adaptive_learn_from_close(self, _trade())
    assert len(learner.closes) == 1
    assert learner.persists == 1
    kw = learner.closes[0]
    assert kw["pnl"] == 42.5
    assert kw["score"] == 3.1
    assert kw["regime"] == "BULL"
    assert kw["hour_minute"] == "14:05"  # from entry_time
    assert kw["tags"] == ["strat:ORB_BREAKOUT"]
    assert kw["per_factor_z"] == {}  # breakdown not persisted yet
    assert kw["human_override"] is False


@pytest.mark.asyncio
async def test_close_hook_noop_without_learner():
    self = SimpleNamespace(adaptive_learner=None)
    # Must not raise even though no learner is attached.
    await StrategyOrchestrator._adaptive_learn_from_close(self, _trade())


@pytest.mark.asyncio
async def test_close_hook_noop_when_pnl_missing():
    learner = _FakeLearner()
    self = SimpleNamespace(adaptive_learner=learner)
    await StrategyOrchestrator._adaptive_learn_from_close(self, _trade(pnl=None))
    assert learner.closes == []  # a NULL-pnl close is not an outcome
    assert learner.persists == 0


@pytest.mark.asyncio
async def test_close_hook_falls_back_to_regime_at_entry():
    learner = _FakeLearner()
    # P.98 review2 [K3] — enforced-mode contract (see above).
    self = SimpleNamespace(adaptive_learner=learner, regime_enforce_gates=True)
    await StrategyOrchestrator._adaptive_learn_from_close(
        self, _trade(regime=None, regime_at_entry="BEAR")
    )
    assert learner.closes[0]["regime"] == "BEAR"


@pytest.mark.asyncio
async def test_close_hook_swallows_learner_errors():
    class _Boom:
        def on_trade_close(self, **kw):
            raise RuntimeError("boom")

        async def persist(self):  # pragma: no cover - not reached
            pass

    self = SimpleNamespace(adaptive_learner=_Boom())
    # A learner bug must never break the trade-close path.
    await StrategyOrchestrator._adaptive_learn_from_close(self, _trade())
