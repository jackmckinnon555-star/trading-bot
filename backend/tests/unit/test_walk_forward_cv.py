"""Unit tests for the P.27.B walk-forward CV revert checker."""
from __future__ import annotations
from typing import Any

import pytest

from app.modules.strategies.backtest_validator import (
    VERDICT_FAIL,
    VERDICT_INSUFFICIENT,
    VERDICT_PASS,
    BacktestVerdict,
)
from app.modules.strategies.walk_forward_cv import WalkForwardCv


# ─────────────────────────── fakes ───────────────────────────


class _FakeStateRepo:
    def __init__(self, store: dict[str, Any] | None = None) -> None:
        self.store: dict[str, Any] = dict(store or {})

    async def get(self, key: str):
        return self.store.get(key)

    async def set(self, key: str, value):
        self.store[key] = value


class _FakeAudit:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    async def record(self, *, action: str, user: str, payload: dict[str, Any]) -> None:
        self.records.append({"action": action, "user": user, "payload": payload})


class _FakeValidator:
    def __init__(self, verdict_by_param: dict[str, str]) -> None:
        self.verdict_by_param = verdict_by_param
        self.calls: list[tuple] = []

    async def validate(
        self, *, strategy_id, param, current_value, proposed_value, window_days=60
    ) -> BacktestVerdict:
        self.calls.append((strategy_id, param, current_value, proposed_value))
        v = self.verdict_by_param.get(param, VERDICT_PASS)
        return BacktestVerdict(
            verdict=v,
            strategy_id=strategy_id,
            param=param,
            current_value=current_value,
            proposed_value=proposed_value,
            sharpe_current=0.4 if v == VERDICT_FAIL else 0.5,
            sharpe_proposed=0.3 if v == VERDICT_FAIL else 0.6,
            calmar_current=None,
            calmar_proposed=None,
            max_dd_current_pct=None,
            max_dd_proposed_pct=None,
            n_trades_current=35,
            n_trades_proposed=35,
            window_days=window_days,
            reasons=("test fixture",),
            ts="2026-04-30T15:00:00+00:00",
        )


# ─────────────────────────── tests ───────────────────────────


@pytest.mark.asyncio
async def test_run_once_keeps_when_validator_passes():
    """A tuned param that still validates must NOT revert."""
    repo = _FakeStateRepo({
        "strategy_MOMENTUM_V2_tuned_params": {"max_spread_bps": 7.2},
    })
    audit = _FakeAudit()
    cv = WalkForwardCv(
        validator=_FakeValidator({"max_spread_bps": VERDICT_PASS}),
        engine_state_repo=repo,
        audit_logger=audit,
    )
    summary = await cv.run_once()
    assert summary.n_kept >= 1
    assert summary.n_reverted == 0
    # Override unchanged.
    assert repo.store["strategy_MOMENTUM_V2_tuned_params"]["max_spread_bps"] == 7.2


@pytest.mark.asyncio
async def test_run_once_reverts_when_validator_fails():
    """A tuned param that no longer beats default must revert."""
    repo = _FakeStateRepo({
        "strategy_MOMENTUM_V2_tuned_params": {"max_spread_bps": 7.2},
    })
    audit = _FakeAudit()
    cv = WalkForwardCv(
        validator=_FakeValidator({"max_spread_bps": VERDICT_FAIL}),
        engine_state_repo=repo,
        audit_logger=audit,
    )
    summary = await cv.run_once()
    assert summary.n_reverted == 1
    # Override flipped to default (10.0 per learning_bounds — P.50).
    assert repo.store["strategy_MOMENTUM_V2_tuned_params"]["max_spread_bps"] == 10.0
    # Prior value preserved.
    assert (
        repo.store["strategy_MOMENTUM_V2_tuned_params"]["max_spread_bps_prior"]
        == 7.2
    )
    # Audit row written.
    assert any(r["action"] == "WALK_FORWARD_REVERTED" for r in audit.records)


@pytest.mark.asyncio
async def test_run_once_keeps_on_insufficient_data():
    """INSUFFICIENT_DATA defaults to keep — we don't have evidence
    to revert."""
    repo = _FakeStateRepo({
        "strategy_MOMENTUM_V2_tuned_params": {"max_spread_bps": 7.2},
    })
    audit = _FakeAudit()
    cv = WalkForwardCv(
        validator=_FakeValidator({"max_spread_bps": VERDICT_INSUFFICIENT}),
        engine_state_repo=repo,
        audit_logger=audit,
    )
    summary = await cv.run_once()
    assert summary.n_reverted == 0
    assert repo.store["strategy_MOMENTUM_V2_tuned_params"]["max_spread_bps"] == 7.2


@pytest.mark.asyncio
async def test_run_once_skips_params_at_default():
    """No override → no work to do."""
    repo = _FakeStateRepo({})
    audit = _FakeAudit()
    cv = WalkForwardCv(
        validator=_FakeValidator({"max_spread_bps": VERDICT_FAIL}),
        engine_state_repo=repo,
        audit_logger=audit,
    )
    summary = await cv.run_once()
    assert summary.n_reverted == 0
    assert summary.n_skipped > 0


@pytest.mark.asyncio
async def test_run_once_skips_when_override_equals_default():
    """If the override exactly matches the default we don't bother."""
    repo = _FakeStateRepo({
        "strategy_MOMENTUM_V2_tuned_params": {"max_spread_bps": 10.0},
    })
    cv = WalkForwardCv(
        validator=_FakeValidator({"max_spread_bps": VERDICT_FAIL}),
        engine_state_repo=repo,
    )
    summary = await cv.run_once()
    assert summary.n_reverted == 0
    assert summary.n_skipped > 0


@pytest.mark.asyncio
async def test_run_once_handles_no_repo():
    cv = WalkForwardCv(
        validator=_FakeValidator({}),
        engine_state_repo=None,
    )
    summary = await cv.run_once()
    assert summary.n_reverted == 0
    assert summary.n_kept == 0
