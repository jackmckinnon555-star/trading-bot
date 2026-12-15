"""HTTP-surface tests for backend/app/api/tenants.py (P.72 audit).

WHY THIS FILE EXISTS: tenant coverage so far lives at the repo layer
(test_tenant_repo.py) and in the adversarial-input suite
(test_tenant_isolation.py — header parsing, SQL-injection ids, master-key
503). What's missing is a plain CRUD contract test of the routes
themselves: create → list → read-back via /me, credential flag round-trips
(set / clear / metadata-only update), 404s for unknown tenant ids on every
parameterized route, and cross-tenant visibility THROUGH the API — tenant
A's credential state must never surface in tenant B's `/api/tenants/me`
view. If a route is renamed, a response field dropped, or the serializer
starts leaking plaintext, this file breaks before the operator does.

Auth posture (documented, not assumed): per the module docstring in
app/api/tenants.py, the API is gated only by the resolver-bound
X-Tenant-Id header until JWT lands (P.F+). The middleware accepts any
well-formed id without membership validation, so these tests pin the
CURRENT contract: unknown ids resolve as "unknown" at /me and 404 on
parameterized routes.

Uses the canonical conftest `app`/`client` fixtures (real lifespan, tmp
SQLite). TRA_MASTER_KEY is set per-test where encryption is exercised —
the key is resolved lazily at request time, so a test-body setenv works.
"""
from __future__ import annotations

import pytest

MASTER_KEY_HEX = "ab" * 32  # 32 bytes → valid AES-256 key


def _items_by_id(list_body: dict) -> dict[str, dict]:
    return {t["id"]: t for t in list_body["items"]}


# ─────────────────────── CRUD round-trip ───────────────────────


@pytest.mark.asyncio
async def test_create_tenant_round_trips_through_list_and_me(client):
    r = await client.post(
        "/api/tenants",
        json={"id": "acme", "display_name": "Acme Corp", "plan": "pro"},
    )
    assert r.status_code == 200
    created = r.json()
    assert created["ok"] is True
    assert created["id"] == "acme"
    assert created["display_name"] == "Acme Corp"
    assert created["plan"] == "pro"
    assert created["active"] is True
    assert created["alpaca_paper"] is True  # model default
    assert created["has_alpaca_credentials"] is False
    assert created["has_anthropic_credentials"] is False
    assert created["has_finnhub_credentials"] is False

    # Read back via the list route.
    r = await client.get("/api/tenants")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    tenants = _items_by_id(body)
    assert "acme" in tenants
    assert "default" in tenants  # lifespan upserts the default tenant
    assert tenants["acme"]["display_name"] == "Acme Corp"
    assert tenants["acme"]["plan"] == "pro"

    # Read back as the resolved tenant via /me + X-Tenant-Id header.
    r = await client.get(
        "/api/tenants/me", headers={"X-Tenant-Id": "acme"}
    )
    assert r.status_code == 200
    me = r.json()
    assert me["tenant_id"] == "acme"
    assert me["resolved"] == "ok"
    assert me["plan"] == "pro"
    assert me["active"] is True


@pytest.mark.asyncio
async def test_create_tenant_empty_id_rejected_422(client):
    # CreateTenantIn enforces min_length=1 — the request never reaches
    # the repo, FastAPI validation answers 422.
    r = await client.post("/api/tenants", json={"id": ""})
    assert r.status_code == 422


# ─────────────────────── credential updates (the "U" in CRUD) ───────────────────────


@pytest.mark.asyncio
async def test_set_credentials_flips_flags_and_never_echoes_plaintext(
    client, monkeypatch
):
    monkeypatch.setenv("TRA_MASTER_KEY", MASTER_KEY_HEX)
    await client.post("/api/tenants", json={"id": "credco"})

    r = await client.post(
        "/api/tenants/credco/credentials",
        json={
            "alpaca_key": "AK_PLAINTEXT_MARKER",
            "alpaca_secret": "SECRET_PLAINTEXT_MARKER",
            "finnhub_key": "FH_PLAINTEXT_MARKER",
        },
    )
    assert r.status_code == 200
    assert r.json() == {"ok": True, "tenant_id": "credco"}
    # The credential write response must not echo the submitted secrets.
    assert "AK_PLAINTEXT_MARKER" not in r.text
    assert "SECRET_PLAINTEXT_MARKER" not in r.text

    r = await client.get(
        "/api/tenants/me", headers={"X-Tenant-Id": "credco"}
    )
    me = r.json()
    assert me["has_alpaca_credentials"] is True
    assert me["has_finnhub_credentials"] is True
    assert me["has_anthropic_credentials"] is False  # untouched
    # Serializer exposes booleans only — no key material, encrypted or not.
    assert "AK_PLAINTEXT_MARKER" not in r.text
    assert "SECRET_PLAINTEXT_MARKER" not in r.text
    assert "FH_PLAINTEXT_MARKER" not in r.text


@pytest.mark.asyncio
async def test_empty_string_clears_credential_none_leaves_unchanged(
    client, monkeypatch
):
    monkeypatch.setenv("TRA_MASTER_KEY", MASTER_KEY_HEX)
    await client.post("/api/tenants", json={"id": "clearco"})
    await client.post(
        "/api/tenants/clearco/credentials",
        json={
            "alpaca_key": "AKX",
            "alpaca_secret": "ASX",
            "anthropic_key": "ANX",
        },
    )

    # Clear only the alpaca key ("" clears; omitted fields stay None →
    # unchanged, per the CredentialsIn contract).
    r = await client.post(
        "/api/tenants/clearco/credentials", json={"alpaca_key": ""}
    )
    assert r.status_code == 200

    r = await client.get(
        "/api/tenants/me", headers={"X-Tenant-Id": "clearco"}
    )
    me = r.json()
    # has_alpaca_credentials requires BOTH key and secret — clearing the
    # key alone must flip it off.
    assert me["has_alpaca_credentials"] is False
    # The anthropic credential was not in the second payload → unchanged.
    assert me["has_anthropic_credentials"] is True


@pytest.mark.asyncio
async def test_alpaca_paper_toggle_works_without_master_key(
    client, monkeypatch
):
    # Metadata-only update: no plaintext credentials submitted, so the
    # encryption layer (and therefore TRA_MASTER_KEY) must not be needed.
    monkeypatch.delenv("TRA_MASTER_KEY", raising=False)
    monkeypatch.delenv("TRA_MASTER_KEY_v1", raising=False)
    await client.post("/api/tenants", json={"id": "paperco"})

    r = await client.post(
        "/api/tenants/paperco/credentials", json={"alpaca_paper": False}
    )
    assert r.status_code == 200

    r = await client.get(
        "/api/tenants/me", headers={"X-Tenant-Id": "paperco"}
    )
    me = r.json()
    assert me["alpaca_paper"] is False
    assert me["has_alpaca_credentials"] is False  # nothing else changed


# ─────────────────────── lifecycle (soft delete) ───────────────────────


@pytest.mark.asyncio
async def test_deactivate_reactivate_round_trip(client):
    await client.post("/api/tenants", json={"id": "lifer"})

    r = await client.post("/api/tenants/lifer/deactivate")
    assert r.status_code == 200
    assert r.json() == {"ok": True, "tenant_id": "lifer", "active": False}

    # Soft delete: the tenant stays in the (active_only=False) list, just
    # flagged inactive — history is preserved.
    r = await client.get("/api/tenants")
    tenants = _items_by_id(r.json())
    assert tenants["lifer"]["active"] is False

    r = await client.post("/api/tenants/lifer/reactivate")
    assert r.status_code == 200
    assert r.json() == {"ok": True, "tenant_id": "lifer", "active": True}

    r = await client.get("/api/tenants")
    assert _items_by_id(r.json())["lifer"]["active"] is True


# ─────────────────────── unknown-id → 404 ───────────────────────


@pytest.mark.asyncio
async def test_credentials_for_unknown_tenant_404(client):
    r = await client.post(
        "/api/tenants/ghost/credentials", json={"alpaca_paper": True}
    )
    assert r.status_code == 404
    assert "ghost" in r.json()["detail"]


@pytest.mark.asyncio
async def test_lifecycle_routes_unknown_tenant_404(client):
    r = await client.post("/api/tenants/ghost/deactivate")
    assert r.status_code == 404
    r = await client.post("/api/tenants/ghost/reactivate")
    assert r.status_code == 404


# ─────────────────────── cross-tenant isolation via the API ───────────────────────


@pytest.mark.asyncio
async def test_tenant_a_credentials_invisible_through_tenant_b_views(
    client, monkeypatch
):
    """Everything through HTTP: create two tenants, give A credentials,
    then verify B's tenant-scoped view shows no trace of them — neither
    the flags nor the plaintext."""
    monkeypatch.setenv("TRA_MASTER_KEY", MASTER_KEY_HEX)
    await client.post("/api/tenants", json={"id": "tenant_a"})
    await client.post("/api/tenants", json={"id": "tenant_b"})

    r = await client.post(
        "/api/tenants/tenant_a/credentials",
        json={
            "alpaca_key": "A_ONLY_KEY_MARKER",
            "alpaca_secret": "A_ONLY_SECRET_MARKER",
            "anthropic_key": "A_ONLY_ANTHROPIC_MARKER",
        },
    )
    assert r.status_code == 200

    # Tenant B's resolved view: own row, no credential flags, no leakage.
    r = await client.get(
        "/api/tenants/me", headers={"X-Tenant-Id": "tenant_b"}
    )
    b_me = r.json()
    assert b_me["tenant_id"] == "tenant_b"
    assert b_me["resolved"] == "ok"
    assert b_me["has_alpaca_credentials"] is False
    assert b_me["has_anthropic_credentials"] is False
    assert "A_ONLY" not in r.text

    # Tenant A's resolved view still reflects its own credentials.
    r = await client.get(
        "/api/tenants/me", headers={"X-Tenant-Id": "tenant_a"}
    )
    a_me = r.json()
    assert a_me["has_alpaca_credentials"] is True
    assert a_me["has_anthropic_credentials"] is True
    assert "A_ONLY" not in r.text  # flags only, never key material


@pytest.mark.asyncio
async def test_me_with_unknown_tenant_header_resolves_unknown(client):
    """Current auth posture (pre-JWT): the middleware accepts any
    well-formed id without membership validation; /me answers
    resolved='unknown' and exposes no tenant row data."""
    r = await client.get(
        "/api/tenants/me", headers={"X-Tenant-Id": "intruder"}
    )
    assert r.status_code == 200
    body = r.json()
    assert body == {"tenant_id": "intruder", "resolved": "unknown"}
    # No serialized tenant fields for an id that has no row.
    assert "has_alpaca_credentials" not in body
