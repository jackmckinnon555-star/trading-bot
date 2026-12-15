"""P.83 — POST /api/reports/regenerate (confirm-gated watermark clear)."""
from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

_SEED = {
    "daily": "2026-07-20", "weekly": "2026-W29", "monthly": "2026-06",
    "quarterly": "2026-Q2", "seasonal": "2026-BEST6", "annual": "2025",
}


async def _client(app):
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


@pytest.mark.asyncio
async def test_rejects_without_the_confirm_word(app):
    async with await _client(app) as c:
        r = await c.post("/api/reports/regenerate", json={"confirm": "yes"})
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_unknown_cadence_is_422(app):
    async with await _client(app) as c:
        r = await c.post(
            "/api/reports/regenerate",
            json={"confirm": "REGENERATE", "cadences": ["hourly"]},
        )
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_clears_requested_cadences_and_reports_old_labels(app):
    repo = app.state.engine_state_repo
    await repo.set("report_last_sent", dict(_SEED))

    async with await _client(app) as c:
        r = await c.post(
            "/api/reports/regenerate",
            json={"confirm": "REGENERATE", "cadences": ["daily", "monthly"]},
        )
    assert r.status_code == 200
    body = r.json()
    assert body["cleared"] == {"daily": "2026-07-20", "monthly": "2026-06"}

    remaining = await repo.get("report_last_sent")
    assert "daily" not in remaining and "monthly" not in remaining
    assert remaining["weekly"] == "2026-W29"  # untouched


@pytest.mark.asyncio
async def test_no_cadences_clears_all_six(app):
    repo = app.state.engine_state_repo
    await repo.set("report_last_sent", dict(_SEED))
    async with await _client(app) as c:
        r = await c.post(
            "/api/reports/regenerate", json={"confirm": "REGENERATE"}
        )
    assert r.status_code == 200
    assert len(r.json()["cleared"]) == 6
    assert await repo.get("report_last_sent") == {}
