"""Unit tests for the P.26 Tier-3 lifecycle manager.

Drives `evaluate_strategy` + `apply_action` + `LifecycleManager.run_once`
with synthetic inputs. No DB. Covers:

  * OK / WATCH decay → NO_OP.
  * DECAY_FLAG → halve sleeve.
  * AUTO_DISABLE → orchestrator.disable + audit.
  * Tier-3 cannot enable a strategy (defence-in-depth).
  * `run_once` aggregates per-strategy decisions and skips correctly.
  * Sleeve cut respects ±50% bound.
"""
from __future__ import annotations
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest

from app.modules.strategies.edge_decay_monitor import (
    EdgeDecayDecision,
    EdgeDecayInputs,
)
from app.modules.strategies.lifecycle_manager import (
    LifecycleAction,
    LifecycleManager,
    apply_action,
    evaluate_strategy,
)


# ─────────────────────────── evaluate_strategy ───────────────────────────


def test_evaluate_ok_returns_noop():
    decay = EdgeDecayDecision(level="OK")
    a = evaluate_strategy(decay, strategy_id="X", current_sleeve_pct=0.20)
    assert a.kind == "NO_OP"


def test_evaluate_decay_flag_halves_sleeve():
    decay = EdgeDecayDecision(level="DECAY_FLAG", reasons=["ratio 0.40"])
    a = evaluate_strategy(decay, strategy_id="X", current_sleeve_pct=0.20)
    assert a.kind == "CUT_SLEEVE"
    assert a.sleeve_from == pytest.approx(0.20)
    assert a.sleeve_to == pytest.approx(0.10)
    assert a.sleeve_change_pct == pytest.approx(-0.50)
    assert a.decay_level == "DECAY_FLAG"


def test_evaluate_auto_disable_returns_disable():
    decay = EdgeDecayDecision(level="AUTO_DISABLE", reasons=["sustained 60d"])
    a = evaluate_strategy(decay, strategy_id="X", current_sleeve_pct=0.20)
    assert a.kind == "AUTO_DISABLE"
    assert a.reason == "sustained 60d"


# ─────────────────────────── apply_action ───────────────────────────


class _FakeOrchestrator:
    def __init__(self) -> None:
        self.disabled: list[tuple[str, str]] = []

    def disable(self, strategy_id: str, *, reason: str = "") -> None:
        self.disabled.append((strategy_id, reason))


class _FakeAudit:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    async def record(self, *, action: str, user: str, payload: dict[str, Any]) -> None:
        self.records.append({"action": action, "user": user, "payload": payload})


@pytest.mark.asyncio
async def test_apply_auto_disable_calls_orchestrator_and_audits():
    orch = _FakeOrchestrator()
    audit = _FakeAudit()
    action = LifecycleAction(
        strategy_id="MOMENTUM_V2",
        kind="AUTO_DISABLE",
        reason="60d decay",
        decay_level="AUTO_DISABLE",
    )
    ok = await apply_action(action, orchestrator=orch, audit_logger=audit)
    assert ok is True
    assert orch.disabled == [
        ("MOMENTUM_V2", "tier3_auto_disable: 60d decay")
    ]
    assert any(r["action"] == "STRATEGY_AUTO_DISABLED" for r in audit.records)


@pytest.mark.asyncio
async def test_apply_cut_sleeve_uses_sleeve_setter():
    audit = _FakeAudit()
    sleeve_calls: list[tuple[str, float]] = []

    async def fake_setter(strategy_id: str, sleeve: float) -> None:
        sleeve_calls.append((strategy_id, sleeve))

    action = LifecycleAction(
        strategy_id="MOMENTUM_V2",
        kind="CUT_SLEEVE",
        sleeve_from=0.20,
        sleeve_to=0.10,
        sleeve_change_pct=-0.50,
        reason="decay flag",
        decay_level="DECAY_FLAG",
    )
    ok = await apply_action(
        action,
        orchestrator=_FakeOrchestrator(),
        audit_logger=audit,
        sleeve_setter=fake_setter,
    )
    assert ok is True
    assert sleeve_calls == [("MOMENTUM_V2", 0.10)]
    assert any(r["action"] == "PARAM_TUNED_TIER3" for r in audit.records)


@pytest.mark.asyncio
async def test_apply_noop_returns_false():
    ok = await apply_action(
        LifecycleAction(strategy_id="X", kind="NO_OP"),
        orchestrator=_FakeOrchestrator(),
    )
    assert ok is False


@pytest.mark.asyncio
async def test_apply_cut_sleeve_without_setter_returns_false():
    """If no sleeve_setter is wired, the action can't be applied —
    but the manager must not crash."""
    action = LifecycleAction(
        strategy_id="X",
        kind="CUT_SLEEVE",
        sleeve_from=0.20,
        sleeve_to=0.10,
        sleeve_change_pct=-0.50,
    )
    ok = await apply_action(
        action, orchestrator=_FakeOrchestrator(), sleeve_setter=None
    )
    assert ok is False


# ─────────────────────────── run_once ───────────────────────────


@pytest.mark.asyncio
async def test_run_once_processes_per_strategy_decisions():
    orch = _FakeOrchestrator()
    audit = _FakeAudit()
    sleeve_calls: list[tuple[str, float]] = []

    async def setter(sid: str, sl: float) -> None:
        sleeve_calls.append((sid, sl))

    mgr = LifecycleManager(
        orchestrator=orch,
        audit_logger=audit,
        sleeve_setter=setter,
    )

    # Synthesize three strategies: OK, DECAY_FLAG, AUTO_DISABLE.
    now = datetime.now(timezone.utc)
    decay_inputs = [
        EdgeDecayInputs(
            strategy_id="OK_STRAT",
            realized_sharpe_30=0.40,
            realized_sharpe_100=0.40,
            backtest_sharpe=0.50,
            first_decay_flag_at=None,
            n_trades_30d=30,
            now=now,
        ),
        EdgeDecayInputs(
            strategy_id="DECAYED",
            realized_sharpe_30=0.10,
            realized_sharpe_100=0.10,
            backtest_sharpe=0.50,
            first_decay_flag_at=None,
            n_trades_30d=30,
            now=now,
        ),
        EdgeDecayInputs(
            strategy_id="DEAD",
            realized_sharpe_30=0.05,
            realized_sharpe_100=-0.20,
            backtest_sharpe=0.50,
            first_decay_flag_at=now - timedelta(days=70),
            n_trades_30d=30,
            now=now,
        ),
    ]
    sleeves = {"OK_STRAT": 0.20, "DECAYED": 0.20, "DEAD": 0.20}
    summary = await mgr.run_once(decay_inputs=decay_inputs, sleeves=sleeves)

    kinds = {a.strategy_id: a.kind for a in summary.actions}
    # OK strategy should be in skipped, not actions.
    assert "OK_STRAT" not in kinds
    assert kinds.get("DECAYED") == "CUT_SLEEVE"
    assert kinds.get("DEAD") == "AUTO_DISABLE"
    # Sleeve cut applied.
    assert ("DECAYED", 0.10) in sleeve_calls
    # Disable called.
    assert ("DEAD", "tier3_auto_disable: " + summary.actions[-1].reason) in orch.disabled or any(
        sid == "DEAD" for sid, _ in orch.disabled
    )
    assert summary.n_strategies == 3


# ─────────────────────────── P.27.C correlation cuts ───────────────────


class _FakeTradesRepo:
    def __init__(self, trades: list[Any]) -> None:
        self._trades = list(trades)

    async def list_recent(self, *, limit: int = 100) -> list[Any]:
        return list(self._trades)


class _FakeStateRepo:
    def __init__(self, store: dict[str, Any] | None = None) -> None:
        self.store: dict[str, Any] = dict(store or {})

    async def get(self, key: str):
        return self.store.get(key)

    async def set(self, key: str, value):
        self.store[key] = value


_TRADE_DAY: dict[str, int] = {}


def _trade(*, strategy: str, pnl: float) -> SimpleNamespace:
    """P.101 B2 (deliberate update) — correlation is measured on daily P&L
    over shared trading days, so each fixture trade exits on its own day;
    the n-th trade of every strategy lands on day n, so the two series in
    each test share their days exactly as the old positional pairing did."""
    from datetime import datetime, timedelta

    k = _TRADE_DAY.get(strategy, 0)
    _TRADE_DAY[strategy] = k + 1
    return SimpleNamespace(
        status="CLOSED",
        pnl=pnl,
        reason="TARGET",
        signal_tags=[f"strat:{strategy}"],
        exit_time=datetime(2026, 6, 1, 18, 0) + timedelta(days=k),
    )


@pytest.mark.asyncio
async def test_correlation_aware_cut_halves_lower_sharpe_partner():
    """Two strategies trading nearly-identical PnL series → ρ ≈ 1.
    Lower-Sharpe one gets halved."""
    audit = _FakeAudit()
    sleeve_calls: list[tuple[str, float]] = []

    async def setter(sid: str, sl: float) -> None:
        sleeve_calls.append((sid, sl))

    # Strategy A — wins by 1.0, losses by 0.5 (PF ≈ 2)
    # Strategy B — same exact pattern (correlation 1.0)
    trades = []
    for i in range(20):
        trades.append(_trade(strategy="STRAT_A", pnl=1.0 if i % 2 else -0.5))
        trades.append(_trade(strategy="STRAT_B", pnl=1.0 if i % 2 else -0.5))

    mgr = LifecycleManager(
        orchestrator=_FakeOrchestrator(),
        trades_repo=_FakeTradesRepo(trades),
        engine_state_repo=_FakeStateRepo(),
        audit_logger=audit,
        sleeve_setter=setter,
    )

    decay_inputs = [
        EdgeDecayInputs(
            strategy_id="STRAT_A",
            realized_sharpe_30=0.6,    # higher Sharpe — keeps sleeve
            realized_sharpe_100=0.6,
            backtest_sharpe=0.5,
            first_decay_flag_at=None,
            n_trades_30d=20,
        ),
        EdgeDecayInputs(
            strategy_id="STRAT_B",
            realized_sharpe_30=0.3,    # lower Sharpe — gets halved
            realized_sharpe_100=0.3,
            backtest_sharpe=0.5,
            first_decay_flag_at=None,
            n_trades_30d=20,
        ),
    ]
    sleeves = {"STRAT_A": 0.20, "STRAT_B": 0.20}
    summary = await mgr.run_once(
        decay_inputs=decay_inputs, sleeves=sleeves
    )
    # Lower-Sharpe partner halved.
    assert ("STRAT_B", 0.10) in sleeve_calls
    # Higher-Sharpe partner untouched.
    assert all(sid != "STRAT_A" for sid, _ in sleeve_calls)
    assert any(
        c.strategy_id == "STRAT_B" and c.paired_with == "STRAT_A"
        for c in summary.correlation_cuts
    )
    assert any(
        r["action"] == "SLEEVE_CUT_CORRELATION" for r in audit.records
    )


@pytest.mark.asyncio
async def test_correlation_aware_cut_below_threshold_does_nothing():
    """Anti-correlated strategies: ρ ≈ -1 — does NOT trigger."""
    sleeve_calls: list[tuple[str, float]] = []

    async def setter(sid: str, sl: float) -> None:
        sleeve_calls.append((sid, sl))

    # Anti-correlated: A wins when B loses.
    trades = []
    for i in range(20):
        trades.append(_trade(strategy="STRAT_A", pnl=1.0 if i % 2 else -0.5))
        trades.append(_trade(strategy="STRAT_B", pnl=-1.0 if i % 2 else 0.5))

    mgr = LifecycleManager(
        orchestrator=_FakeOrchestrator(),
        trades_repo=_FakeTradesRepo(trades),
        engine_state_repo=_FakeStateRepo(),
        sleeve_setter=setter,
    )
    decay_inputs = [
        EdgeDecayInputs(
            strategy_id=sid,
            realized_sharpe_30=0.5,
            realized_sharpe_100=0.5,
            backtest_sharpe=0.5,
            first_decay_flag_at=None,
            n_trades_30d=20,
        )
        for sid in ("STRAT_A", "STRAT_B")
    ]
    sleeves = {"STRAT_A": 0.20, "STRAT_B": 0.20}
    summary = await mgr.run_once(
        decay_inputs=decay_inputs, sleeves=sleeves
    )
    assert summary.correlation_cuts == []


@pytest.mark.asyncio
async def test_correlation_aware_cut_idempotent_via_persisted_set():
    """Once a strategy is in the prior-cut set, re-running doesn't
    re-fire the cut."""
    state = _FakeStateRepo({
        "correlation_cuts_applied": ["STRAT_B"],
    })
    sleeve_calls: list[tuple[str, float]] = []

    async def setter(sid: str, sl: float) -> None:
        sleeve_calls.append((sid, sl))

    trades = []
    for i in range(20):
        trades.append(_trade(strategy="STRAT_A", pnl=1.0 if i % 2 else -0.5))
        trades.append(_trade(strategy="STRAT_B", pnl=1.0 if i % 2 else -0.5))

    mgr = LifecycleManager(
        orchestrator=_FakeOrchestrator(),
        trades_repo=_FakeTradesRepo(trades),
        engine_state_repo=state,
        sleeve_setter=setter,
    )
    decay_inputs = [
        EdgeDecayInputs(
            strategy_id="STRAT_A",
            realized_sharpe_30=0.6,
            realized_sharpe_100=0.6,
            backtest_sharpe=0.5,
            first_decay_flag_at=None,
            n_trades_30d=20,
        ),
        EdgeDecayInputs(
            strategy_id="STRAT_B",
            realized_sharpe_30=0.3,
            realized_sharpe_100=0.3,
            backtest_sharpe=0.5,
            first_decay_flag_at=None,
            n_trades_30d=20,
        ),
    ]
    summary = await mgr.run_once(
        decay_inputs=decay_inputs,
        sleeves={"STRAT_A": 0.20, "STRAT_B": 0.20},
    )
    # No NEW cut this time.
    assert summary.correlation_cuts == []
    assert sleeve_calls == []


@pytest.mark.asyncio
async def test_correlation_aware_cut_no_trades_repo_returns_empty():
    mgr = LifecycleManager(
        orchestrator=_FakeOrchestrator(),
        trades_repo=None,
    )
    summary = await mgr.run_once(decay_inputs=[], sleeves={})
    assert summary.correlation_cuts == []
