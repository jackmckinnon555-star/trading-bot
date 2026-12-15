"""Smoke tests for the /api/baseline endpoints (P.41.H Phase B).

The default `app` fixture boots with `baseline_enabled=False`, so the
endpoints return their `enabled=False` shape. This confirms the routes
are registered + the no-baseline graceful path works.
"""
from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient


@pytest.mark.asyncio
async def test_baseline_state_disabled_returns_ok_shape(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/baseline/state")
    assert r.status_code == 200
    body = r.json()
    assert body["enabled"] is False
    assert body["books"] == []
    assert body["tick_count"] == 0


@pytest.mark.asyncio
async def test_baseline_reset_rejects_when_disabled(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.post("/api/baseline/reset")
    assert r.status_code == 409
    assert "baseline subsystem not running" in r.text.lower()


@pytest.mark.asyncio
async def test_baseline_recent_trades_disabled_shape(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/baseline/recent-trades?limit=10")
    assert r.status_code == 200
    body = r.json()
    assert body["enabled"] is False
    assert body["trades"] == []


# ───────────────────────── P.41.H.D — Phase D additions ─────────────────────────


@pytest.mark.asyncio
async def test_baseline_generate_rejects_when_disabled(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.post("/api/baseline/reports/generate")
    assert r.status_code == 409


@pytest.mark.asyncio
async def test_baseline_enable_then_disable_round_trip(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        # Enable
        r = await c.post("/api/baseline/enable")
        assert r.status_code == 200
        body = r.json()
        assert body["enabled"] is True
        assert body["restart_required"] is True

        # Verify settings reflect persisted value
        r = await c.get("/api/settings/baseline")
        assert r.status_code == 200
        assert r.json()["enabled"] is True

        # Disable
        r = await c.post("/api/baseline/disable")
        assert r.status_code == 200
        assert r.json()["enabled"] is False

        # Verify settings reflect
        r = await c.get("/api/settings/baseline")
        assert r.status_code == 200
        assert r.json()["enabled"] is False


@pytest.mark.asyncio
async def test_baseline_settings_update_capital_tiers_and_starting_equity(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.post(
            "/api/settings/baseline",
            json={
                "starting_equity": 25_000.0,
                "capital_tiers": [10_000, 50_000, 250_000],
                "drawdown_pause_pct": 0.3,
            },
        )
        assert r.status_code == 200
        body = r.json()
        assert body["starting_equity"] == 25_000.0
        assert body["capital_tiers"] == [10_000.0, 50_000.0, 250_000.0]
        assert body["drawdown_pause_pct"] == pytest.approx(0.3)

        # Re-read; should match.
        r = await c.get("/api/settings/baseline")
        assert r.status_code == 200
        again = r.json()
        assert again["starting_equity"] == 25_000.0
        assert again["capital_tiers"] == [10_000.0, 50_000.0, 250_000.0]


# ───────────────────────── P.41.I — period_kind endpoints ─────────────────────────


@pytest.mark.asyncio
async def test_baseline_reports_list_period_kind_filter(app):
    """`?period_kind=MONTHLY` returns only MONTHLY rows; no period_kind
    returns all rows interleaved. Empty DB → empty list either way."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/baseline/reports?period_kind=MONTHLY")
        assert r.status_code == 200
        body = r.json()
        assert body["enabled"] is True
        assert body["period_kind"] == "MONTHLY"
        assert body["reports"] == []

        # Bad period_kind → 400
        r = await c.get("/api/baseline/reports?period_kind=DECADAL")
        assert r.status_code == 400


@pytest.mark.asyncio
async def test_baseline_reports_detail_404_for_missing_period(app):
    """Missing report by (period_kind, period_label) → 404."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/baseline/reports/MONTHLY/2026-05")
        assert r.status_code == 404


@pytest.mark.asyncio
async def test_baseline_generate_invalid_period_kind_rejected(app):
    """Bad period_kind on POST generate → 409 (since runner is disabled)
    or 400 (if validation happens first)."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.post(
            "/api/baseline/reports/generate?period_kind=WEEKLY"
        )
        # Runner disabled by default — 409 expected.
        assert r.status_code == 409


@pytest.mark.asyncio
async def test_baseline_settings_rejects_invalid(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        # Negative starting equity
        r = await c.post(
            "/api/settings/baseline",
            json={"starting_equity": -1.0},
        )
        assert r.status_code == 400

        # Empty tiers
        r = await c.post(
            "/api/settings/baseline",
            json={"capital_tiers": []},
        )
        assert r.status_code == 400

        # Too many tiers
        r = await c.post(
            "/api/settings/baseline",
            json={
                "capital_tiers": [1, 2, 3, 4, 5, 6, 7],
            },
        )
        assert r.status_code == 400

        # Invalid drawdown_pause_pct
        r = await c.post(
            "/api/settings/baseline",
            json={"drawdown_pause_pct": 1.5},
        )
        assert r.status_code == 400
