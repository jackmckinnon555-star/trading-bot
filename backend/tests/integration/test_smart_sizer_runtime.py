"""SmartSizer runtime integration — proves the production code path
populates `open_positions` and `equity_history` correctly.

P.14 F1 + F2 acceptance:
> F1: SmartSizer.correlation_with_book is always 0 in production
> F2: SmartSizer.portfolio_dd_from_peak_pct is always 0 in production
>
> The orchestrator must populate `open_positions` from the trades repo
> and `equity_history` from its rolling cache so the runtime checks
> actually fire — not just the unit tests with manually-injected data.
"""
from __future__ import annotations
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest
import pytest_asyncio



@pytest_asyncio.fixture
async def demo_app(monkeypatch, tmp_path):
    """Boot the full lifespan in DEMO mode so the orchestrator + executor
    + DemoBroker stack is real (not mocked)."""
    monkeypatch.setenv("ALPACA_KEY", "")
    monkeypatch.setenv("ALPACA_SECRET", "")
    monkeypatch.setenv("MODE", "DEMO")
    monkeypatch.setenv("DEMO_REPLAY_LOOP", "0")
    monkeypatch.setenv(
        "DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    )
    monkeypatch.chdir(tmp_path)

    from app.config import Settings
    from app.db.models import Base
    from app.db.session import Database
    from app.main import create_app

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
    from app.lifespan import lifespan as lifespan_cm

    async with lifespan_cm(app):
        yield app


# ───────────────────────── F1 — correlation kill in production ─────────────────────────


@pytest.mark.asyncio
async def test_open_positions_populated_from_trades_repo(demo_app):
    """After a trade row exists in the DB, the next orchestrator
    `_build_ctx()` must include that symbol in `open_positions`.

    Without P.14 F1's fix, this dict was always {} → SmartSizer's
    correlation kill was a no-op."""
    orch = demo_app.state.orchestrator
    executor = demo_app.state.executor

    # Insert a trade row directly via the wired repo. We bypass
    # PaperExecutor.submit() (which would also need a sized OrderPlan)
    # since this test only needs to prove the repo-fed dict population.
    await executor.trades.insert(
        {
            "symbol": "AAPL",
            "side": "BUY",
            "entry_time": datetime.now(timezone.utc),
            "entry_price": 100.0,
            "qty": 10,
            "status": "OPEN",
            "alpaca_order_id": "runtime-test-aapl",
            "idempotency_key": "runtime-test-aapl-coid",
            "source": "LIVE",
        }
    )
    # Build a fresh ctx; open_positions should now have AAPL.
    ctx = await orch._build_ctx()
    assert "AAPL" in ctx.open_positions
    assert ctx.open_positions["AAPL"].symbol == "AAPL"


@pytest.mark.asyncio
async def test_equity_history_populated_after_account_refresh(demo_app):
    """After `_refresh_account_cache` fires, `_build_ctx()` must surface
    a non-empty `equity_history` so SmartSizer's DD haircut has data."""
    orch = demo_app.state.orchestrator
    # Three explicit refreshes seed the rolling cache. The orchestrator's
    # tick loop may add more entries between calls, so we assert ">= 3"
    # rather than an exact count.
    for _ in range(3):
        await orch._refresh_account_cache()
    ctx = await orch._build_ctx()
    assert len(ctx.equity_history) >= 3
    assert all(v > 0 for v in ctx.equity_history)


@pytest.mark.asyncio
async def test_capability_ctx_used_for_register():
    """`register()` is called from sync code; it must use the lightweight
    capability ctx, not trigger an event-loop-blocking coroutine."""
    from app.modules.strategies.orchestrator import StrategyOrchestrator

    orch = StrategyOrchestrator(
        tenant_id="default",
        market_data=None,
        sizer=MagicMock(),
        executor=MagicMock(),
        kill_switch=MagicMock(killed=False),
        broadcaster=None,
        audit_logger=None,
    )
    cap_ctx = orch._build_capability_ctx()
    # Capability ctx is intentionally synchronous and zeroed — the only
    # thing it answers is "do we have anthropic / finnhub / etc?".
    assert cap_ctx.equity == 0.0
    assert cap_ctx.open_positions == {}
    assert cap_ctx.equity_history == []
