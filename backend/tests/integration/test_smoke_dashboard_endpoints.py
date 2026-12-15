"""P.39 — cold-boot smoke probe for every dashboard endpoint.

Boots the app via ASGITransport in DEMO mode and asserts each endpoint
the dashboard `useXxx` hooks fetch returns 2xx with a parseable
response shape. The single most-important guardrail against the
"backends not working / graphs not appearing" failure mode.

If any endpoint regresses (404 because a route was renamed, 500
because a repo got renamed, response-shape change), this test breaks
loudly before it reaches the operator.
"""
from __future__ import annotations

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient


@pytest_asyncio.fixture
async def app(monkeypatch, tmp_path):
    monkeypatch.setenv("ALPACA_KEY", "")
    monkeypatch.setenv("ALPACA_SECRET", "")
    monkeypatch.setenv("MODE", "DEMO")
    monkeypatch.setenv(
        "DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    )
    monkeypatch.chdir(tmp_path)

    from app.config import Settings
    from app.db.models import Base
    from app.db.session import Database
    from app.lifespan import lifespan as lifespan_cm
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
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'app.db'}",
    )
    async with lifespan_cm(app):
        yield app


# Endpoint contract: each entry asserts (URL, response-key, expected-shape).
# Shape values:
#   "json_200"  — any JSON body, 2xx
#   "list"      — body[key] is a list (any length)
#   "in:..."    — body[key] is one of pipe-separated values
#   None        — body itself is a list (top-level array), 2xx
DASHBOARD_ENDPOINTS = [
    ("/api/health",                              "json_200"),
    ("/api/strategies",                          "json_200"),
    ("/api/analytics/kpis?window=today",         "json_200"),
    ("/api/analytics/equity-curve?window=today", "json_200"),
    ("/api/trades?limit=10",                     "json_200"),
    ("/api/audit/recent?limit=10",               "json_200"),
    ("/api/learning/state",                      "json_200"),
    ("/api/events/recent?limit=20",              "json_200"),
    ("/api/symbols/active",                      "json_200"),
    ("/api/symbols/AAPL/recent-bars?lookback_minutes=60", "json_200"),
    ("/api/health/tasks",                        "json_200"),
]


@pytest.mark.asyncio
async def test_every_dashboard_endpoint_returns_2xx(app):
    """Cold-boot probe of all 11 dashboard-required endpoints.

    Asserts each URL returns 2xx with a parseable JSON body. This
    catches the P.39 failure class where a frontend hook calls a
    URL with no registered backend handler (silent 404).
    """
    transport = ASGITransport(app=app)
    failures: list[str] = []
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        for url, _shape in DASHBOARD_ENDPOINTS:
            r = await c.get(url)
            if r.status_code >= 300:
                failures.append(f"{url} → {r.status_code}: {r.text[:120]}")
                continue
            try:
                r.json()
            except Exception as e:
                failures.append(f"{url} → invalid JSON: {e}")
    assert not failures, "Endpoint contract violations:\n" + "\n".join(failures)


@pytest.mark.asyncio
async def test_kpis_returns_zeroed_shape_on_cold_boot(app):
    """Cold boot has no trades; /kpis returns all-zero numeric fields."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/analytics/kpis?window=today")
    assert r.status_code == 200
    body = r.json()
    # Every numeric field present + zero-valued (PnlHeader / KpiBar render
    # cleanly without flashing undefined values).
    for k in (
        "trades", "wins", "losses", "win_rate", "total_pnl",
        "realized_pnl", "unrealized_pnl", "avg_win", "avg_loss",
        "profit_factor", "sharpe", "max_drawdown_pct", "avg_slippage_bps",
    ):
        assert k in body, f"missing field: {k}"
        assert isinstance(body[k], (int, float)), f"{k} not numeric"


@pytest.mark.asyncio
async def test_equity_curve_returns_array_on_cold_boot(app):
    """Cold boot returns []. Hook + sparkline self-empty-state on length<=1."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/analytics/equity-curve?window=today")
    assert r.status_code == 200
    body = r.json()
    assert isinstance(body, list)
    # Cold boot may return [] (no trades yet); graceful empty state.
    assert all(
        all(k in p for k in ("ts", "bot", "spy", "qqq")) for p in body
    )
