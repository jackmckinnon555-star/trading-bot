"""P.55.A2 — Tier-2 tuner + walk-forward CV skip relaxed params
outside LIVE.

In DEMO/PAPER the relaxed constructor values (RELAXED_PARAMS) govern
the entry gates; a Tier-2 write or a walk-forward "revert to default"
would land in engine_state and silently overwrite them with LIVE-band
values mid-session. Both tiers must skip those (strategy, param)
pairs when mode != LIVE — and process them normally in LIVE.
"""
from __future__ import annotations

import pytest

from app.modules.strategies.learning_bounds import RELAXED_PARAMS
from app.modules.strategies.param_tuner import ParamTuner
from app.modules.strategies.walk_forward_cv import WalkForwardCv


class _FakeTradesRepo:
    async def list_recent(self, limit=2000):
        return []


class _FakeEngineState:
    def __init__(self, store=None):
        self.store = store or {}
        self.writes: list[tuple[str, object]] = []

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value):
        self.writes.append((key, value))
        self.store[key] = value


class _CountingValidator:
    def __init__(self):
        self.calls = 0

    async def validate(self, **kwargs):
        self.calls += 1
        from types import SimpleNamespace

        # FAIL → walk-forward would revert if it got this far.
        return SimpleNamespace(
            verdict="FAIL", reason="synthetic", reasons=[], metrics={}
        )


@pytest.mark.asyncio
async def test_param_tuner_skips_relaxed_in_paper():
    tuner = ParamTuner(
        trades_repo=_FakeTradesRepo(),
        engine_state_repo=_FakeEngineState(),
        mode="PAPER",
    )
    summary = await tuner.run_once()
    skipped_relaxed = [
        s for s in summary.skipped if s.endswith(":relaxed_in_paper")
    ]
    tunable_relaxed_keys = {
        f"{sid}.{name}" for (sid, name) in RELAXED_PARAMS
    }
    assert skipped_relaxed, "expected relaxed-param skips in PAPER"
    for entry in skipped_relaxed:
        assert entry.rsplit(":", 1)[0] in tunable_relaxed_keys
    assert not summary.proposals


@pytest.mark.asyncio
async def test_param_tuner_processes_relaxed_in_live():
    tuner = ParamTuner(
        trades_repo=_FakeTradesRepo(),
        engine_state_repo=_FakeEngineState(),
        mode="LIVE",
    )
    summary = await tuner.run_once()
    assert not any(
        ":relaxed_in_" in s for s in summary.skipped
    ), "LIVE must not skip params for relaxation"


@pytest.mark.asyncio
async def test_walk_forward_skips_relaxed_override_in_paper():
    # A tuned override EXISTS for a relaxed param — in PAPER the CV
    # must not even validate it (a FAIL verdict would revert it to the
    # LIVE default, un-relaxing the session).
    validator = _CountingValidator()
    state = _FakeEngineState(
        store={
            # P.84 — MOMENTUM_V2 retired (its relaxation entry left the
            # table); CALENDAR's min_score is the surviving relaxed
            # example param (relaxed 0.6, LIVE default 0.8).
            "strategy_CALENDAR_SEASONALITY_tuned_params": {"min_score": 0.7},
        }
    )
    cv = WalkForwardCv(
        validator=validator, engine_state_repo=state, mode="PAPER"
    )
    summary = await cv.run_once()
    assert validator.calls == 0
    assert summary.n_reverted == 0
    assert state.writes == []
    assert summary.n_skipped >= len(RELAXED_PARAMS)


@pytest.mark.asyncio
async def test_walk_forward_processes_relaxed_override_in_live():
    validator = _CountingValidator()
    state = _FakeEngineState(
        store={
            # P.84 — MOMENTUM_V2 retired (its relaxation entry left the
            # table); CALENDAR's min_score is the surviving relaxed
            # example param (relaxed 0.6, LIVE default 0.8).
            "strategy_CALENDAR_SEASONALITY_tuned_params": {"min_score": 0.7},
        }
    )
    cv = WalkForwardCv(
        validator=validator, engine_state_repo=state, mode="LIVE"
    )
    await cv.run_once()
    assert validator.calls >= 1  # the override WAS revert-checked
