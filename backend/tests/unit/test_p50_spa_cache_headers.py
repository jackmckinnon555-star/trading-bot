"""P.99 Batch 5 — an already-open window always lands on the new UI.

The operator's Edge ``--app`` window survived an install still running the old
bundle: ``index.html`` went out with no Cache-Control, so the window could
keep a stale copy naming the old hashed files. Now every index.html response
is ``no-cache`` (revalidated on each load) and the content-hashed files under
``/assets`` are ``immutable`` (a name never changes content).

Built against a throwaway ``web_static`` dir; the ASGI transport never runs
the lifespan, so no engine starts.
"""
from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from app import main as main_mod


@pytest.fixture
def web_static(tmp_path: Path) -> Path:
    root = tmp_path / "web_static"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text(
        '<!doctype html><div id="root"></div>', encoding="utf-8"
    )
    (root / "assets" / "index-abc123.js").write_text("console.log(1)", encoding="utf-8")
    (root / "favicon.svg").write_text("<svg/>", encoding="utf-8")
    return root


@pytest_asyncio.fixture
async def spa(monkeypatch, web_static: Path):
    monkeypatch.setattr(main_mod, "_resolve_web_static", lambda: web_static)
    app = main_mod.create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.mark.asyncio
async def test_root_index_is_never_served_from_cache(spa):
    r = await spa.get("/")
    assert r.status_code == 200
    assert 'id="root"' in r.text
    assert r.headers.get("cache-control") == "no-cache"


@pytest.mark.asyncio
async def test_client_routed_path_index_is_never_served_from_cache(spa):
    r = await spa.get("/paper")
    assert r.status_code == 200
    assert 'id="root"' in r.text
    assert r.headers.get("cache-control") == "no-cache"


@pytest.mark.asyncio
async def test_a_versioned_open_still_gets_a_fresh_index(spa):
    r = await spa.get("/?v=p50.0")
    assert r.status_code == 200
    assert r.headers.get("cache-control") == "no-cache"


@pytest.mark.asyncio
async def test_hashed_assets_are_immutable(spa):
    r = await spa.get("/assets/index-abc123.js")
    assert r.status_code == 200
    cc = r.headers.get("cache-control", "")
    assert "immutable" in cc
    assert "max-age=31536000" in cc


@pytest.mark.asyncio
async def test_a_missing_asset_is_a_plain_404_not_cached(spa):
    r = await spa.get("/assets/missing-000.js")
    assert r.status_code == 404
    assert "immutable" not in r.headers.get("cache-control", "")


@pytest.mark.asyncio
async def test_unhashed_root_files_are_not_marked_immutable(spa):
    r = await spa.get("/favicon.svg")
    assert r.status_code == 200
    assert "immutable" not in r.headers.get("cache-control", "")


@pytest.mark.asyncio
async def test_unknown_api_routes_still_404_as_json(spa):
    r = await spa.get("/api/nope")
    assert r.status_code == 404
    assert r.json()["detail"] == "unknown api route /api/nope"
