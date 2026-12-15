"""P.54 — keyless PAPER *boot* wires the engine via the built-in key.

P.53 gave the runtime DEMO→PAPER switch (soft_restart) the built-in
shared-paper-key fallback, but the LIFESPAN boot path kept requiring
user keys — so an operator whose persisted mode was PAPER got a dead
"dashboard-only" engine on every app relaunch (proved empirically by
the p41.7.8 launch-verify). These tests pin the boot path.
"""
from __future__ import annotations

import pytest

from tests.integration.test_soft_restart_full_suite import (
    EXPECTED_PAPER_IDS,
    _mk_app,
)


@pytest.mark.asyncio
async def test_keyless_paper_boot_wires_engine_via_builtin(
    monkeypatch, tmp_path
):
    app = await _mk_app(tmp_path, monkeypatch, mode="PAPER")
    # AFTER _mk_app (which clears them for the keyless-guard tests).
    monkeypatch.setenv("TRA_BUILTIN_ALPACA_DATA_KEY", "PKBUILTINFAKEFAKE")
    monkeypatch.setenv(
        "TRA_BUILTIN_ALPACA_DATA_SECRET", "builtinsecretbuiltinsecret"
    )
    from app.lifespan import lifespan as lifespan_cm

    async with lifespan_cm(app):
        # The whole point: NOT dashboard-only.
        assert app.state.orchestrator is not None
        assert app.state.engine is app.state.orchestrator
        assert app.state.executor is not None
        assert app.state.executor.mode == "PAPER"
        registered = set(app.state.orchestrator.slots.keys())
        assert EXPECTED_PAPER_IDS <= registered
        # The built-in key is paper-only: never a live client.
        assert app.state.alpaca is not None


@pytest.mark.asyncio
async def test_keyless_live_boot_stays_dashboard_only(monkeypatch, tmp_path):
    """LIVE never falls back to the built-in key — keyless LIVE boots
    dashboard-only exactly as before."""
    app = await _mk_app(tmp_path, monkeypatch, mode="LIVE")
    monkeypatch.setenv("TRA_BUILTIN_ALPACA_DATA_KEY", "PKBUILTINFAKEFAKE")
    monkeypatch.setenv(
        "TRA_BUILTIN_ALPACA_DATA_SECRET", "builtinsecretbuiltinsecret"
    )
    from app.lifespan import lifespan as lifespan_cm

    async with lifespan_cm(app):
        assert app.state.orchestrator is None
        assert app.state.alpaca is None


@pytest.mark.asyncio
async def test_paper_boot_probe_unusable_account_sets_broker_note(
    monkeypatch, tmp_path
):
    """P.77.0 — when the broker account exists but has NO usable money
    fields, the boot probe raises BrokerAccountUnusable → the boot logs
    it ONCE, sets `app.state.broker_note` (surfaced on
    /api/health/summary), and CONTINUES booting the engine (the
    last-known-equity fallbacks keep sizing alive)."""
    from app.modules.market_data.alpaca_client import (
        AlpacaClient,
        BrokerAccountUnusable,
    )

    app = await _mk_app(tmp_path, monkeypatch, mode="PAPER")
    monkeypatch.setenv("TRA_BUILTIN_ALPACA_DATA_KEY", "PKBUILTINFAKEFAKE")
    monkeypatch.setenv(
        "TRA_BUILTIN_ALPACA_DATA_SECRET", "builtinsecretbuiltinsecret"
    )

    async def _unusable(self):
        raise BrokerAccountUnusable("equity/portfolio_value/cash all None")

    monkeypatch.setattr(AlpacaClient, "get_account", _unusable)
    from app.lifespan import lifespan as lifespan_cm

    async with lifespan_cm(app):
        # The honest note is set…
        note = getattr(app.state, "broker_note", None)
        assert note is not None and "last" in note.lower()
        # …and the boot was NOT blocked: the engine is wired.
        assert app.state.orchestrator is not None
        assert app.state.executor is not None


@pytest.mark.asyncio
async def test_paper_boot_probe_transient_failure_no_note(
    monkeypatch, tmp_path
):
    """A generic probe failure (DNS blip at boot) keeps the existing
    resilience: warn + continue, NO broker_note (the account isn't known
    to be unusable — it's just unreachable right now)."""
    from app.modules.market_data.alpaca_client import AlpacaClient

    app = await _mk_app(tmp_path, monkeypatch, mode="PAPER")
    monkeypatch.setenv("TRA_BUILTIN_ALPACA_DATA_KEY", "PKBUILTINFAKEFAKE")
    monkeypatch.setenv(
        "TRA_BUILTIN_ALPACA_DATA_SECRET", "builtinsecretbuiltinsecret"
    )

    async def _dns_down(self):
        raise ConnectionError("getaddrinfo failed")

    monkeypatch.setattr(AlpacaClient, "get_account", _dns_down)
    from app.lifespan import lifespan as lifespan_cm

    async with lifespan_cm(app):
        assert getattr(app.state, "broker_note", None) is None
        assert app.state.orchestrator is not None
