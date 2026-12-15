"""Unit tests for the P.26 Tier-2 param tuner.

Drives `evaluate_strategy` + `apply_proposal` + `ParamTuner.run_once`
with synthetic trade lists. No DB. Covers:

  * Each heuristic fires only when its trigger condition holds.
  * Sample size < 30 → no proposal (noise floor).
  * Proposed value always within Tier-2 band.
  * `apply_proposal` writes engine_state + audit + cooldown.
  * `apply_proposal` raises on out-of-band values (defence in depth).
  * `ParamTuner.run_once` skips when no trades match a strategy.
  * Cooldown blocks a second tune on the same param within 24h.
"""
from __future__ import annotations
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import pytest

from app.modules.strategies.learning_bounds import (
    lookup_param,
    tier2_band,
)
from app.modules.strategies.param_tuner import (
    ParamTuner,
    TunerProposal,
    apply_proposal,
    evaluate_strategy,
    heuristic_atr_stop_mult,
    heuristic_max_spread_bps,
    heuristic_min_score,
)


def _trade(
    *,
    pnl: float = 1.0,
    status: str = "CLOSED",
    slippage_bps: float | None = 5.0,
    entry_time: datetime | None = None,
    strategy: str = "MOMENTUM_V2",
) -> SimpleNamespace:
    return SimpleNamespace(
        id=0,
        symbol="AAPL",
        side="BUY",
        pnl=pnl,
        status=status,
        slippage_bps=slippage_bps,
        signal_tags=[f"strat:{strategy}"],
        entry_time=entry_time or datetime.now(timezone.utc),
        regime="BULL",
        regime_at_entry="BULL",
    )


# ─────────────────────────── heuristics ───────────────────────────


def test_max_spread_heuristic_fires_above_threshold():
    spec = lookup_param("MOMENTUM_V2", "max_spread_bps")
    assert spec is not None
    # 30 trades with median slippage 12.5 bps; P.50 default cap is 10.0
    # (heuristic fires above default × 1.10 = 11.0) → trigger.
    trades = [_trade(slippage_bps=12.5) for _ in range(30)]
    proposed, reason = heuristic_max_spread_bps(spec, trades)
    assert proposed is not None
    assert reason is not None and "median_slippage" in reason
    lo, hi = tier2_band(spec)
    assert lo <= proposed <= hi


def test_max_spread_heuristic_skips_below_sample_size():
    spec = lookup_param("MOMENTUM_V2", "max_spread_bps")
    assert spec is not None
    trades = [_trade(slippage_bps=20.0) for _ in range(10)]  # under 30
    proposed, reason = heuristic_max_spread_bps(spec, trades)
    assert proposed is None and reason is None


def test_max_spread_heuristic_skips_when_within_budget():
    spec = lookup_param("MOMENTUM_V2", "max_spread_bps")
    assert spec is not None
    # 30 trades all ~5 bps — well below the 10-bps cap (P.50).
    trades = [_trade(slippage_bps=5.0) for _ in range(30)]
    proposed, reason = heuristic_max_spread_bps(spec, trades)
    assert proposed is None


def test_min_score_heuristic_fires_when_undertraded():
    spec = lookup_param("MOMENTUM_V2", "min_score")
    assert spec is not None
    # 30 trades over 30 days, win rate 60% → less than expected ~60.
    trades = [_trade(pnl=1.0) for _ in range(20)] + [
        _trade(pnl=-0.5) for _ in range(10)
    ]
    proposed, reason = heuristic_min_score(spec, trades)
    assert proposed is not None
    assert proposed < spec.default  # lowering threshold


def test_min_score_heuristic_skips_when_winrate_low():
    spec = lookup_param("MOMENTUM_V2", "min_score")
    assert spec is not None
    # 30 trades, 30% win rate — don't lower the threshold; we'd just
    # add more losing trades.
    trades = [_trade(pnl=1.0) for _ in range(9)] + [
        _trade(pnl=-1.0) for _ in range(21)
    ]
    proposed, reason = heuristic_min_score(spec, trades)
    assert proposed is None


def test_atr_stop_mult_fires_when_loss_dominates():
    spec = lookup_param("MOMENTUM_V2", "atr_stop_mult")
    assert spec is not None
    # avg_loss = -3.0, avg_win = 1.0 → ratio 3.0 > 2.0 → fires.
    trades = [_trade(pnl=1.0) for _ in range(15)] + [
        _trade(pnl=-3.0) for _ in range(15)
    ]
    proposed, reason = heuristic_atr_stop_mult(spec, trades)
    assert proposed is not None
    assert proposed > spec.default  # raise multiplier


def test_atr_stop_mult_skips_when_balanced():
    spec = lookup_param("MOMENTUM_V2", "atr_stop_mult")
    assert spec is not None
    trades = [_trade(pnl=1.0) for _ in range(15)] + [
        _trade(pnl=-1.5) for _ in range(15)
    ]
    proposed, reason = heuristic_atr_stop_mult(spec, trades)
    assert proposed is None


# ─────────────────────────── evaluate_strategy ───────────────────────────


def test_evaluate_strategy_produces_in_band_proposal():
    spec = lookup_param("MOMENTUM_V2", "max_spread_bps")
    assert spec is not None
    trades = [_trade(slippage_bps=12.0) for _ in range(30)]
    proposal = evaluate_strategy(spec, trades)
    assert proposal is not None
    assert proposal.strategy_id == "MOMENTUM_V2"
    assert proposal.name == "max_spread_bps"
    assert proposal.from_value == spec.default
    lo, hi = tier2_band(spec)
    assert lo <= proposal.to_value <= hi
    assert proposal.n_trades_observed >= 30


def test_evaluate_strategy_returns_none_on_unknown_param():
    # Synthesize a ParamSpec whose name has no registered heuristic.
    from app.modules.strategies.learning_bounds import ParamSpec
    spec = ParamSpec(
        strategy_id="X",
        name="totally_made_up",
        default=1.0,
        band_pct=0.20,
        min_value=0.5,
        max_value=2.0,
        desc="",
    )
    assert evaluate_strategy(spec, [_trade() for _ in range(30)]) is None


# ─────────────────────────── apply_proposal ───────────────────────────


class _FakeRepo:
    def __init__(self) -> None:
        self.store: dict[str, Any] = {}
        self.set_calls: list[tuple[str, Any]] = []

    async def get(self, key: str) -> Any:
        return self.store.get(key)

    async def set(self, key: str, value: Any) -> None:
        self.store[key] = value
        self.set_calls.append((key, value))


class _FakeAudit:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    async def record(self, *, action: str, user: str, payload: dict[str, Any]) -> None:
        self.records.append({"action": action, "user": user, "payload": payload})


@pytest.mark.asyncio
async def test_apply_proposal_writes_engine_state_and_audit():
    spec = lookup_param("MOMENTUM_V2", "max_spread_bps")
    assert spec is not None
    proposal = TunerProposal(
        strategy_id="MOMENTUM_V2",
        name="max_spread_bps",
        from_value=spec.default,
        to_value=spec.default * 0.90,
        reason="median_slippage spike",
        confidence=0.6,
        n_trades_observed=30,
    )
    repo = _FakeRepo()
    audit = _FakeAudit()
    ok = await apply_proposal(proposal, engine_state_repo=repo, audit_logger=audit)
    assert ok is True
    assert "strategy_MOMENTUM_V2_tuned_params" in repo.store
    overrides = repo.store["strategy_MOMENTUM_V2_tuned_params"]
    assert overrides["max_spread_bps"] == proposal.to_value
    # Prior value preserved for revert.
    assert overrides["max_spread_bps_prior"] == proposal.from_value
    # Cooldown timestamp written.
    assert "param_tuner_last_apply_MOMENTUM_V2_max_spread_bps" in repo.store
    # Audit row written.
    assert any(r["action"] == "PARAM_TUNED_TIER2" for r in audit.records)


@pytest.mark.asyncio
async def test_apply_proposal_rejects_out_of_band():
    spec = lookup_param("MOMENTUM_V2", "max_spread_bps")
    assert spec is not None
    proposal = TunerProposal(
        strategy_id="MOMENTUM_V2",
        name="max_spread_bps",
        from_value=spec.default,
        to_value=spec.default * 1.50,  # 50% over default — outside ±20% band
        reason="bug — should never reach apply()",
        confidence=0.6,
        n_trades_observed=30,
    )
    repo = _FakeRepo()
    audit = _FakeAudit()
    ok = await apply_proposal(proposal, engine_state_repo=repo, audit_logger=audit)
    assert ok is False
    # Nothing written.
    assert repo.store == {}
    assert audit.records == []


# ─────────────────────────── ParamTuner.run_once ───────────────────────────


class _FakeTradesRepo:
    def __init__(self, trades: list[Any]) -> None:
        self.trades = trades

    async def list_recent(self, *, limit: int = 100) -> list[Any]:
        return list(self.trades)


@pytest.mark.asyncio
async def test_param_tuner_run_once_emits_proposals_for_matching_strategies():
    # 30 trades with high slippage tagged for MOMENTUM_V2.
    trades = [_trade(slippage_bps=12.0) for _ in range(30)]
    tuner = ParamTuner(
        trades_repo=_FakeTradesRepo(trades),
        engine_state_repo=_FakeRepo(),
        audit_logger=_FakeAudit(),
    )
    result = await tuner.run_once()
    proposed_params = {(p.strategy_id, p.name) for p in result.proposals}
    # Tier 2 should propose a max_spread_bps reduction.
    assert ("MOMENTUM_V2", "max_spread_bps") in proposed_params
    assert result.n_strategies >= 1


@pytest.mark.asyncio
async def test_param_tuner_run_once_respects_cooldown():
    spec = lookup_param("MOMENTUM_V2", "max_spread_bps")
    assert spec is not None
    repo = _FakeRepo()
    # Pre-seed cooldown to "now" so the tuner sees an active cooldown.
    repo.store["param_tuner_last_apply_MOMENTUM_V2_max_spread_bps"] = (
        datetime.now(timezone.utc).isoformat()
    )
    trades = [_trade(slippage_bps=12.0) for _ in range(30)]
    tuner = ParamTuner(
        trades_repo=_FakeTradesRepo(trades),
        engine_state_repo=repo,
        audit_logger=_FakeAudit(),
    )
    result = await tuner.run_once()
    # max_spread_bps must NOT appear in proposals because of cooldown.
    skipped_keys = " ".join(result.skipped)
    assert "MOMENTUM_V2.max_spread_bps:cooldown" in skipped_keys


@pytest.mark.asyncio
async def test_param_tuner_run_once_no_trades_falls_through():
    tuner = ParamTuner(
        trades_repo=_FakeTradesRepo([]),
        engine_state_repo=_FakeRepo(),
        audit_logger=_FakeAudit(),
    )
    result = await tuner.run_once()
    assert result.proposals == []
    # Every tunable param skipped with `no_proposal`.
    assert all("no_proposal" in s for s in result.skipped)
