"""P.28.A4 — Correlation auto-clear tests.

Without this fix, a strategy added to `engine_state.correlation_cuts_applied`
stays at half-sleeve indefinitely even after correlations break down.
"""
from __future__ import annotations
from typing import Any

import pytest

from app.modules.strategies.lifecycle_manager import LifecycleManager


class _FakeEngineState:
    def __init__(self, initial: dict | None = None) -> None:
        self.store: dict[str, Any] = dict(initial or {})

    async def get(self, key: str):
        return self.store.get(key)

    async def set(self, key: str, value):
        self.store[key] = value


class _FakeAudit:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def record(self, *, action: str, user: str = "", payload=None):
        self.calls.append({"action": action, "user": user, "payload": payload or {}})


class _FakeTrades:
    def __init__(self, trades: list[Any] | None = None) -> None:
        self.trades = list(trades or [])

    async def list_recent(self, limit: int = 2000):
        return self.trades


def _trade(strategy_id: str, pnl: float, ts: int = 0):
    """Minimal trade shim with the attrs lifecycle_manager reads.

    P.101 B2 (deliberate update) — correlation is now measured on daily P&L
    over SHARED trading days, so each trade carries a real exit timestamp
    (`ts` = the trading day index)."""
    from datetime import datetime, timedelta
    from types import SimpleNamespace
    return SimpleNamespace(
        status="CLOSED",
        pnl=pnl,
        reason="TARGET",
        signal_tags=[f"strat:{strategy_id}"],
        entry_time=ts,
        exit_time=datetime(2026, 6, 1, 18, 0) + timedelta(days=ts),
    )


@pytest.mark.asyncio
async def test_clears_strategy_when_max_rho_drops_below_threshold() -> None:
    """A strategy in prior_cuts whose current ρ < threshold is cleared."""
    # Pre-seed engine_state with a previously-cut strategy.
    es = _FakeEngineState(
        initial={"correlation_cuts_applied": ["STRAT_A"]}
    )
    audit = _FakeAudit()
    # Trades for STRAT_A and STRAT_B that are NEGATIVELY correlated
    # (anti-correlated → max ρ < 0.85 → A's cut should be cleared).
    trades = []
    for i, sign in enumerate([1, -1, 1, -1, 1, -1, 1, -1, 1, -1, 1, -1]):
        trades.append(_trade("STRAT_A", 10.0 * sign, ts=i))
        trades.append(_trade("STRAT_B", -10.0 * sign, ts=i))  # opposite sign

    mgr = LifecycleManager(
        orchestrator=None,
        trades_repo=_FakeTrades(trades),
        engine_state_repo=es,
        audit_logger=audit,
        sleeve_setter=None,
    )

    # Run the correlation step directly with sleeves matching the prior cut.
    cuts = await mgr._correlation_aware_cuts(
        sleeves={"STRAT_A": 0.10, "STRAT_B": 0.20},
        decay_inputs=[],
    )

    # STRAT_A should be cleared from the persisted set.
    persisted = await es.get("correlation_cuts_applied")
    assert "STRAT_A" not in (persisted or [])

    # SLEEVE_RESTORED audit row fired for STRAT_A.
    restore_actions = [
        c for c in audit.calls if c["action"] == "SLEEVE_RESTORED"
    ]
    assert len(restore_actions) == 1
    assert restore_actions[0]["payload"]["strategy_id"] == "STRAT_A"
    # No fresh cuts on this synthetic data.
    assert cuts == []


@pytest.mark.asyncio
async def test_keeps_strategy_when_correlation_still_high() -> None:
    """When ρ stays high, prior cuts persist (no auto-clear)."""
    es = _FakeEngineState(
        initial={"correlation_cuts_applied": ["STRAT_A"]}
    )
    audit = _FakeAudit()

    # Both strategies have IDENTICAL pnl traces → ρ ≈ 1.0
    trades = []
    for i, p in enumerate([10.0, -5.0, 12.0, -3.0, 8.0, -1.0, 9.0, -4.0, 11.0, -2.0]):
        trades.append(_trade("STRAT_A", p, ts=i))
        trades.append(_trade("STRAT_B", p, ts=i))

    mgr = LifecycleManager(
        orchestrator=None,
        trades_repo=_FakeTrades(trades),
        engine_state_repo=es,
        audit_logger=audit,
        sleeve_setter=None,
    )

    await mgr._correlation_aware_cuts(
        sleeves={"STRAT_A": 0.10, "STRAT_B": 0.20},
        decay_inputs=[],
    )

    persisted = await es.get("correlation_cuts_applied")
    # STRAT_A was already in prior_cuts; high-ρ + already-cut means
    # we don't re-fire BUT also don't clear. Final set still contains it.
    assert "STRAT_A" in (persisted or [])

    # No SLEEVE_RESTORED audit row.
    restore_actions = [
        c for c in audit.calls if c["action"] == "SLEEVE_RESTORED"
    ]
    assert len(restore_actions) == 0


@pytest.mark.asyncio
async def test_idempotent_when_no_prior_cuts() -> None:
    """Running auto-clear with no prior cuts changes nothing. The run still
    records that it could not evaluate (no strategies with trades)."""
    es = _FakeEngineState()
    audit = _FakeAudit()
    mgr = LifecycleManager(
        orchestrator=None,
        trades_repo=_FakeTrades([]),
        engine_state_repo=es,
        audit_logger=audit,
        sleeve_setter=None,
    )
    cuts = await mgr._correlation_aware_cuts(sleeves={}, decay_inputs=[])
    assert cuts == []
    # Only the skipped-evaluation row; no cut or restore rows.
    assert [c["action"] for c in audit.calls] == ["LIFECYCLE_CORRELATION_EVALUATED"]
    assert audit.calls[0]["payload"]["skipped_reason"] == "fewer_than_two_strategies_with_trades"
