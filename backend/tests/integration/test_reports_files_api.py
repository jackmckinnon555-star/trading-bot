"""P.88 — the in-app report browser endpoints.

GET /api/reports/files            — full per-cadence listing
GET /api/reports/files/{c}/{f}    — serve one report's HTML (path-safe)
"""
from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient


async def _client(app):
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


def _seed_reports(root):
    """Drop two fake report files under the resolved reports root."""
    (root / "weekly").mkdir(parents=True, exist_ok=True)
    (root / "daily").mkdir(parents=True, exist_ok=True)
    (root / "weekly" / "weekly_2026-W31.html").write_text(
        "<h1>weekly W31</h1>", encoding="utf-8"
    )
    (root / "weekly" / "weekly_2026-W32.html").write_text(
        "<h1>weekly W32</h1>", encoding="utf-8"
    )
    (root / "daily" / "daily_2026-08-10.html").write_text(
        "<h1>daily</h1>", encoding="utf-8"
    )


@pytest.fixture()
def reports_root(app, tmp_path):
    # P.103 round 22 — seeded where the endpoints resolve the folder. Every
    # test runs with TRA_DATA_DIR set (P.99), and that isolation beats the
    # settings override by design (P.83: a scratch instance must never
    # reach the operator's folder), so the override this fixture set was
    # ignored and the listing came back empty.
    from app import paths

    root = paths.user_data_dir() / "reports"
    _seed_reports(root)
    return root


@pytest.mark.asyncio
async def test_lists_all_files_newest_label_first(app, reports_root):
    async with await _client(app) as c:
        r = await c.get("/api/reports/files")
    assert r.status_code == 200
    body = r.json()
    assert body["count"] == 3
    weekly = [f for f in body["files"] if f["cadence"] == "weekly"]
    assert [f["label"] for f in weekly] == ["2026-W32", "2026-W31"]
    daily = [f for f in body["files"] if f["cadence"] == "daily"]
    assert daily[0]["filename"] == "daily_2026-08-10.html"
    assert daily[0]["size_bytes"] > 0
    assert daily[0]["written_at"]


@pytest.mark.asyncio
async def test_serves_a_report_file_as_html(app, reports_root):
    async with await _client(app) as c:
        r = await c.get("/api/reports/files/weekly/weekly_2026-W32.html")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    assert "weekly W32" in r.text


@pytest.mark.asyncio
async def test_unknown_cadence_and_file_404(app, reports_root):
    async with await _client(app) as c:
        r1 = await c.get("/api/reports/files/hourly/hourly_x.html")
        r2 = await c.get("/api/reports/files/weekly/weekly_2099-W01.html")
    assert r1.status_code == 404
    assert r2.status_code == 404


@pytest.mark.asyncio
async def test_traversal_and_wrong_shape_rejected(app, reports_root):
    # A secret OUTSIDE the reports tree must be unreachable.
    secret = reports_root.parent / "secret.html"
    secret.write_text("<h1>secret</h1>", encoding="utf-8")
    async with await _client(app) as c:
        # Filename must match <cadence>_<label>.html exactly.
        r1 = await c.get("/api/reports/files/weekly/..%2F..%2Fsecret.html")
        r2 = await c.get("/api/reports/files/weekly/daily_2026-08-10.html")
        r3 = await c.get("/api/reports/files/weekly/weekly_..%2Fsecret.html")
    assert r1.status_code in (404, 422)
    assert r2.status_code == 404
    assert r3.status_code in (404, 422)
