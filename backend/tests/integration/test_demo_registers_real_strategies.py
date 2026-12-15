"""P.44 — DEMO mode registers the real strategies.

The operator's ask: DEMO should run the *real* strategies (the ones
that would trade live), not just the synthetic MOMENTUM_DEMO
heartbeat. The 5 cited strategies declare `requires=["alpaca"]`;
`StrategyOrchestrator.register()` checks that against the capability
ctx, and `ctx.has("alpaca")` is satisfied by the wired `DemoBroker`
(a broker object IS present in DEMO). This test boots the real
lifespan in DEMO mode with NO Alpaca credentials and asserts the
orchestrator registered the real quant strategies.

yfinance is stubbed to return nothing so the boot does no network
I/O — the DemoBroker falls back to synthetic bars, which does not
affect strategy *registration* (that happens before any streaming).
"""
from __future__ import annotations
from pathlib import Path

import pytest
import pytest_asyncio


@pytest_asyncio.fixture
async def demo_app(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("ALPACA_KEY", "")
    monkeypatch.setenv("ALPACA_SECRET", "")
    monkeypatch.setenv("MODE", "DEMO")
    monkeypatch.setenv("DEMO_REPLAY_LOOP", "0")
    monkeypatch.setenv(
        "DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    )
    monkeypatch.chdir(tmp_path)

    # No-network: yfinance intraday returns nothing -> DemoBroker uses
    # the synthetic fallback. Registration is unaffected.
    from app.modules.market_data.yfinance_client import YFinanceClient

    async def _no_intraday(self, *a, **k):  # noqa: ANN001
        return {}

    monkeypatch.setattr(YFinanceClient, "intraday_bars", _no_intraday)

    from app import paths as _paths

    user_dir = tmp_path / "_userdata"
    user_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(_paths, "user_data_dir", lambda: user_dir)
    monkeypatch.setattr(
        _paths, "first_run_marker_path", lambda: user_dir / ".onboarded"
    )

    from app.config import Settings
    from app.db.models import Base
    from app.db.session import Database
    from app.main import create_app
    from app.lifespan import lifespan as lifespan_cm

    pre_db = await Database.connect(
        f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    )
    await pre_db.run_pragmas()
    async with pre_db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await pre_db.close()

    app = create_app()
    app.state.settings = Settings(
        alpaca_key="",
        alpaca_secret="",
        mode="DEMO",
        demo_replay_loop=False,
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'app.db'}",
    )
    async with lifespan_cm(app):
        yield app


@pytest.mark.asyncio
async def test_demo_registers_real_quant_strategies(demo_app):
    """DEMO boot (no Alpaca keys) must register the real quant
    strategies, not just the MOMENTUM_DEMO heartbeat."""
    orch = getattr(demo_app.state, "orchestrator", None)
    assert orch is not None, "orchestrator not built during DEMO boot"

    slots = set(orch.slots.keys())
    # The pure-quant strategies need only market data (a broker object)
    # — all must register in DEMO.
    for sid in (
        # P.84 — MOMENTUM_V2 retired; SMALL_CAP_RUNNER (the roster's
        # evidence leader) takes its slot in this pin.
        "SMALL_CAP_RUNNER",
        "CALENDAR_SEASONALITY",
        "PAIRS_STAT_ARB",
    ):
        assert sid in slots, (
            f"{sid} missing from DEMO orchestrator slots: {sorted(slots)}"
        )

    # And the synthetic heartbeat is still there as a fallback.
    assert "MOMENTUM_DEMO" in slots

    # P.77.B4 — EARNINGS_SHORT_VOL's data deps are real: keyless (no
    # Finnhub key) it is SKIPPED — blocked-visible with a plain reason —
    # instead of registering as silent dead weight (its keyless earnings
    # calendar + synthetic option chains produced no honest evidence).
    assert "EARNINGS_SHORT_VOL" not in slots
    report = getattr(demo_app.state, "registration_report", None)
    assert report is not None
    assert report.skipped.get("EARNINGS_SHORT_VOL") == (
        "needs Finnhub key — add in Settings"
    )


@pytest.mark.asyncio
async def test_demo_broker_is_wired_with_real_data_source(demo_app):
    """The DEMO broker exposes a `data_source` flag (P.44) so the UI
    can report live vs simulated prices."""
    broker = getattr(demo_app.state, "alpaca", None)
    assert broker is not None
    # P.45.A2 — `data_source` is now a 4-state machine; "degraded" is
    # the expected state in this test (yfinance is stubbed to return
    # nothing, so the boot refresh fails into the grace window).
    assert getattr(broker, "data_source", None) in {
        "live",
        "degraded",
        "replay",
        "simulated",
    }
