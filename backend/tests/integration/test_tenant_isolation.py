"""Adversarial tenant isolation tests (P.F.6).

Per pivot plan §P.13.7. Verifies:
  - TenantResolverMiddleware binds X-Tenant-Id header to request.state.
  - The /api/tenants/me endpoint reflects the resolved tenant.
  - Cross-tenant credential reads are isolated (each tenant's encrypted
    keys are independent).
  - Adversarial attempts (SQL injection, oversized id, control chars)
    are rejected.
"""
from __future__ import annotations

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient


@pytest_asyncio.fixture
async def app(monkeypatch, tmp_path):
    monkeypatch.setenv("ALPACA_KEY", "")
    monkeypatch.setenv("ALPACA_SECRET", "")
    monkeypatch.setenv("MODE", "PAPER")
    monkeypatch.setenv("TRA_MASTER_KEY", "ff" * 32)
    monkeypatch.setenv(
        "DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    )
    monkeypatch.chdir(tmp_path)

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
        mode="PAPER",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'app.db'}",
    )
    async with lifespan_cm(app):
        yield app


# ─────────────────────── header resolution ───────────────────────


@pytest.mark.asyncio
async def test_default_tenant_when_no_header(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/tenants/me")
    body = r.json()
    assert body["tenant_id"] == "default"


@pytest.mark.asyncio
async def test_x_tenant_id_header_resolves(app):
    # Pre-create tenant 'acme'.
    repo = app.state.tenant_repo
    await repo.create(tenant_id="acme", display_name="Acme Corp")

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport, base_url="http://t",
        headers={"X-Tenant-Id": "acme"},
    ) as c:
        r = await c.get("/api/tenants/me")
    body = r.json()
    assert body["tenant_id"] == "acme"
    assert body["resolved"] == "ok"


@pytest.mark.asyncio
async def test_response_echoes_tenant_id(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport, base_url="http://t",
        headers={"X-Tenant-Id": "acme"},
    ) as c:
        r = await c.get("/api/tenants/me")
    assert r.headers.get("X-Tenant-Id") == "acme"


# ─────────────────────── isolation ───────────────────────


@pytest.mark.asyncio
async def test_two_tenants_credentials_are_independent(app):
    repo = app.state.tenant_repo
    await repo.create(tenant_id="alice")
    await repo.create(tenant_id="bob")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        # Alice sets her keys.
        r1 = await c.post(
            "/api/tenants/alice/credentials",
            json={"alpaca_key": "AKALICE_KEY", "alpaca_secret": "alice_secret"},
        )
        assert r1.status_code == 200
        # Bob sets his keys (different).
        r2 = await c.post(
            "/api/tenants/bob/credentials",
            json={"alpaca_key": "AKBOB_KEY", "alpaca_secret": "bob_secret"},
        )
        assert r2.status_code == 200

    alice_row = await repo.get("alice")
    bob_row = await repo.get("bob")

    # Encrypted blobs are different (and look like envelopes).
    assert alice_row.alpaca_key_encrypted != bob_row.alpaca_key_encrypted
    assert ":" in alice_row.alpaca_key_encrypted
    assert ":" in bob_row.alpaca_key_encrypted

    # Plaintext is gone from storage — only the envelope remains.
    assert "AKALICE_KEY" not in alice_row.alpaca_key_encrypted
    assert "AKBOB_KEY" not in bob_row.alpaca_key_encrypted


@pytest.mark.asyncio
async def test_decryption_round_trip_for_each_tenant(app):
    repo = app.state.tenant_repo
    await repo.create(tenant_id="alice")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        await c.post(
            "/api/tenants/alice/credentials",
            json={"alpaca_key": "AKALICE_KEY"},
        )

    row = await repo.get("alice")
    from app.modules import secrets_encryption as enc
    assert enc.decrypt(row.alpaca_key_encrypted) == "AKALICE_KEY"


# ─────────────────────── adversarial inputs ───────────────────────


@pytest.mark.asyncio
async def test_sql_injection_in_tenant_id_rejected_by_validator(app):
    """Tenant IDs are restricted to a safe charset; SQL meta-chars are
    rejected at the middleware before reaching the repo."""
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport, base_url="http://t",
        headers={"X-Tenant-Id": "default'; DROP TABLE tenants;--"},
    ) as c:
        r = await c.get("/api/tenants/me")
    assert r.status_code == 400
    body = r.json()
    assert body["error"] == "invalid_tenant_id"


@pytest.mark.asyncio
async def test_oversized_tenant_id_rejected(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport, base_url="http://t",
        headers={"X-Tenant-Id": "x" * 200},
    ) as c:
        r = await c.get("/api/tenants/me")
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_setting_credentials_without_master_key_returns_503(
    monkeypatch, tmp_path
):
    """Credential write fails closed when the master key is unconfigured."""
    monkeypatch.delenv("TRA_MASTER_KEY", raising=False)
    monkeypatch.delenv("TRA_MASTER_KEY_v1", raising=False)
    monkeypatch.setenv("ALPACA_KEY", "")
    monkeypatch.setenv("ALPACA_SECRET", "")
    monkeypatch.setenv("MODE", "PAPER")
    monkeypatch.setenv(
        "DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    )
    monkeypatch.chdir(tmp_path)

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

    app2 = create_app()
    app2.state.settings = Settings(
        alpaca_key="",
        alpaca_secret="",
        mode="PAPER",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'app.db'}",
    )
    async with lifespan_cm(app2):
        await app2.state.tenant_repo.create(tenant_id="t1")
        transport = ASGITransport(app=app2)
        async with AsyncClient(transport=transport, base_url="http://t") as c:
            r = await c.post(
                "/api/tenants/t1/credentials",
                json={"alpaca_key": "AKXX"},
            )
        assert r.status_code == 503
        body = r.json()
        assert body["detail"]["error"] == "master_key_missing"


# ─────────────────────── tenant CRUD ───────────────────────


@pytest.mark.asyncio
async def test_create_tenant_endpoint(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.post(
            "/api/tenants",
            json={"id": "newco", "display_name": "New Co", "plan": "free"},
        )
    assert r.status_code == 200
    assert r.json()["id"] == "newco"


@pytest.mark.asyncio
async def test_create_duplicate_tenant_returns_409(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        await c.post("/api/tenants", json={"id": "dup"})
        r = await c.post("/api/tenants", json={"id": "dup"})
    assert r.status_code == 409


@pytest.mark.asyncio
async def test_list_tenants_includes_default(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/tenants")
    body = r.json()
    ids = {t["id"] for t in body["items"]}
    assert "default" in ids


# ─────────────────────── billing webhook ───────────────────────


@pytest.mark.asyncio
async def test_billing_webhook_refused_without_secret(app, monkeypatch):
    monkeypatch.delenv("STRIPE_WEBHOOK_SECRET", raising=False)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.post(
            "/api/billing/stripe/webhook",
            json={"type": "checkout.session.completed"},
        )
    assert r.status_code == 503


@pytest.mark.asyncio
async def test_billing_webhook_invalid_signature_returns_400(app, monkeypatch):
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "test_secret")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.post(
            "/api/billing/stripe/webhook",
            content=b'{"type":"checkout.session.completed"}',
            headers={
                "Stripe-Signature": "t=1,v1=fake",
                "Content-Type": "application/json",
            },
        )
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_billing_webhook_valid_signature_updates_plan(app, monkeypatch):
    """End-to-end: signed Stripe payload upgrades the named tenant's plan."""
    import hashlib
    import hmac
    import json
    import time

    secret = "test_secret_xyz"
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", secret)

    repo = app.state.tenant_repo
    await repo.create(tenant_id="paying_user", plan="free")

    payload = {
        "type": "checkout.session.completed",
        "data": {
            "object": {"metadata": {"tenant_id": "paying_user"}}
        },
    }
    body_raw = json.dumps(payload).encode()
    ts = int(time.time())
    sig = hmac.new(
        secret.encode(), f"{ts}.".encode() + body_raw, hashlib.sha256
    ).hexdigest()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.post(
            "/api/billing/stripe/webhook",
            content=body_raw,
            headers={
                "Stripe-Signature": f"t={ts},v1={sig}",
                "Content-Type": "application/json",
            },
        )
    assert r.status_code == 200
    assert r.json()["applied"] is True

    row = await repo.get("paying_user")
    assert row.plan == "paid"
