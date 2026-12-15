"""Lifespan wiring for the event router (P.C.S1).

Verifies:
  - When `edgar_user_agent` is unset, lifespan boots without an EDGAR
    client AND without an event router (Finnhub-only news router would
    require a watchlist; both empty means no router).
  - When `edgar_user_agent` is set, EdgarClient lands on `app.state.edgar`
    and the EventRouter is wired + reachable through PlatformCtx.has().
  - The orchestrator's PlatformCtx exposes `event_router` so strategies
    declaring `requires=["event_router"]` see it.
"""
from __future__ import annotations

import pytest
import pytest_asyncio


async def _bootstrap_db(url: str) -> None:
    from app.db.models import Base
    from app.db.session import Database

    db = await Database.connect(url)
    await db.run_pragmas()
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await db.close()


@pytest_asyncio.fixture
async def app_no_edgar(monkeypatch, tmp_path):
    """No EDGAR UA, no Finnhub key → router is None."""
    monkeypatch.setenv("ALPACA_KEY", "")
    monkeypatch.setenv("ALPACA_SECRET", "")
    monkeypatch.setenv("MODE", "PAPER")
    monkeypatch.setenv("EDGAR_USER_AGENT", "")
    monkeypatch.setenv(
        "DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    )
    monkeypatch.chdir(tmp_path)
    await _bootstrap_db(f"sqlite+aiosqlite:///{tmp_path / 'app.db'}")

    from app.config import Settings
    from app.main import create_app
    from app.lifespan import lifespan as lifespan_cm

    app = create_app()
    app.state.settings = Settings(
        alpaca_key="",
        alpaca_secret="",
        mode="PAPER",
        edgar_user_agent="",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'app.db'}",
    )
    async with lifespan_cm(app):
        yield app


@pytest_asyncio.fixture
async def app_with_edgar(monkeypatch, tmp_path):
    """EDGAR UA set → EdgarClient + EventRouter wired."""
    monkeypatch.setenv("ALPACA_KEY", "")
    monkeypatch.setenv("ALPACA_SECRET", "")
    monkeypatch.setenv("MODE", "PAPER")
    monkeypatch.setenv("EDGAR_USER_AGENT", "TRA Trading test@example.com")
    monkeypatch.setenv(
        "DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    )
    monkeypatch.chdir(tmp_path)
    await _bootstrap_db(f"sqlite+aiosqlite:///{tmp_path / 'app.db'}")

    from app.config import Settings
    from app.main import create_app
    from app.lifespan import lifespan as lifespan_cm

    app = create_app()
    app.state.settings = Settings(
        alpaca_key="",
        alpaca_secret="",
        mode="PAPER",
        edgar_user_agent="TRA Trading test@example.com",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'app.db'}",
    )
    async with lifespan_cm(app):
        yield app


# ───────────────────────── no UA ─────────────────────────


@pytest.mark.asyncio
async def test_lifespan_skips_edgar_when_user_agent_missing(app_no_edgar):
    assert getattr(app_no_edgar.state, "edgar", None) is None
    assert getattr(app_no_edgar.state, "event_router", None) is None


# ───────────────────────── UA set ─────────────────────────


@pytest.mark.asyncio
async def test_lifespan_wires_edgar_when_user_agent_set(app_with_edgar):
    edgar = getattr(app_with_edgar.state, "edgar", None)
    assert edgar is not None
    assert "@" in edgar.user_agent
    router = getattr(app_with_edgar.state, "event_router", None)
    assert router is not None


@pytest.mark.asyncio
async def test_event_router_reachable_via_platform_ctx(app_with_edgar):
    """Strategies see ctx.event_router and ctx.has('event_router') == True."""
    orch = getattr(app_with_edgar.state, "orchestrator", None)
    if orch is None:
        # No orchestrator without Alpaca creds — but the capability ctx
        # is still buildable for register-time checks.
        from app.modules.strategies.orchestrator import StrategyOrchestrator
        from unittest.mock import MagicMock

        orch = StrategyOrchestrator(
            tenant_id="default",
            market_data=None,
            sizer=MagicMock(),
            executor=MagicMock(),
            kill_switch=MagicMock(killed=False),
            edgar=app_with_edgar.state.edgar,
            event_router=app_with_edgar.state.event_router,
        )
    cap_ctx = orch._build_capability_ctx()
    assert cap_ctx.has("edgar") is True
    assert cap_ctx.has("event_router") is True


@pytest.mark.asyncio
async def test_event_router_starts_and_stops_cleanly(app_with_edgar):
    """Lifespan starts the router; teardown stops it without raising."""
    router = app_with_edgar.state.event_router
    assert router.started is True


# ───────────────────────── strategy capability gating ─────────────────────────


@pytest.mark.asyncio
async def test_strategy_requires_event_router_skipped_when_missing(
    app_no_edgar,
):
    """A strategy declaring requires=['event_router'] must NOT register
    when the router isn't wired. This is the gate that protects
    LlmEventStrategy in P.C session 2 from running without inputs."""
    from app.modules.strategies.orchestrator import StrategyOrchestrator
    from unittest.mock import MagicMock

    orch = StrategyOrchestrator(
        tenant_id="default",
        market_data=None,
        sizer=MagicMock(),
        executor=MagicMock(),
        kill_switch=MagicMock(killed=False),
        edgar=None,
        event_router=None,
    )

    fake_strategy = MagicMock()
    fake_strategy.id = "LLM_EVENT"
    fake_strategy.requires = ["event_router"]
    fake_strategy.sleeve_pct = 0.20
    fake_strategy.timeframe = "EVENT_DRIVEN"

    orch.register(fake_strategy)
    assert "LLM_EVENT" not in orch.slots
