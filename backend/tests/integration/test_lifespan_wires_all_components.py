"""P.A.7 acceptance — lifespan wires every claimed component.

This test fails the moment a component is added to the dependency graph
in the pivot plan but missing from `lifespan.py`. It is the canary.
"""
from __future__ import annotations
import pytest


REQUIRED_COMPONENTS = [
    # Always-on (no broker required)
    "db",
    "write_queue",
    "broadcaster",
    "trades_repo",
    "slippage_repo",
    "engine_state_repo",
    "audit_repo",
    "factor_ic_repo",
    "audit_logger",
    "yfinance",
    "anthropic",
    "finnhub",
    "flexis",
    "regime_history",
    "adaptive",
    "optimizer_runner",
    "intraday_margin",
]

# Per P.19.1 these are wired in auto-DEMO mode (DemoBroker swap). The
# reconciler is the lone exception — DemoBroker is its own source of
# truth so there's nothing to reconcile against.
BROKER_OPTIONAL_COMPONENTS = [
    "alpaca",
    "market_data",
    "signal_engine",
    "sizer",
    "executor",
    "kill_switch",
    "engine",            # = orchestrator post-P.B.7
    "orchestrator",      # added in P.B.7
    "sleeve_allocator",  # added in P.B.7
    "daily_loss_breaker",
]


@pytest.mark.asyncio
async def test_lifespan_wires_required_components(app):
    """Every always-on component is non-None on app.state."""
    missing = []
    for name in REQUIRED_COMPONENTS:
        if getattr(app.state, name, None) is None:
            missing.append(name)
    assert not missing, f"lifespan failed to wire: {missing}"


@pytest.mark.asyncio
async def test_broker_components_wired_in_auto_demo(app):
    """P.19.1 — when ALPACA_KEY is empty and MODE is unset, lifespan now
    auto-engages DEMO mode and wires the full broker stack against the
    DemoBroker. The previous behavior of leaving broker components as
    None was operator-hostile: the dashboard rendered empty with no
    obvious path to do anything. The new contract is "always running in
    some mode."
    """
    for name in BROKER_OPTIONAL_COMPONENTS:
        val = getattr(app.state, name, "MISSING")
        assert (
            val != "MISSING"
        ), f"{name} attribute missing entirely from app.state"
        assert val is not None, (
            f"{name} should be wired via DemoBroker in auto-DEMO mode "
            f"(got {val!r})"
        )
    # Confirm the broker is the DemoBroker, not a real AlpacaClient.
    assert app.state.alpaca.__class__.__name__ == "DemoBroker"
    # And confirm the operator-visible mode is DEMO.
    assert (app.state.settings.mode or "").upper() == "DEMO"


@pytest.mark.asyncio
async def test_audit_logger_records_engine_start(app, tmp_path):
    """The startup itself should emit an ENGINE_START audit entry.

    P.95 — asserts ENGINE_START is PRESENT among the boot rows rather than
    that it is the LAST one. Boot legitimately emits further audits after
    it (the wiring self-check runs at the end of startup and audits any
    gap it finds), and pinning "last" makes this test fail for reasons
    that have nothing to do with what it is testing.
    """
    audit = app.state.audit_logger
    last = await audit.audit_repo.last_entry()
    assert last is not None, "no audit row written during startup"
    recent = await audit.audit_repo.recent(limit=50)
    actions = [
        (r.get("action") if isinstance(r, dict) else getattr(r, "action", None))
        for r in recent
    ]
    assert "ENGINE_START" in actions, actions
