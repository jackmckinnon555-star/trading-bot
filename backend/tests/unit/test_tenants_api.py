"""P.72 lock-in — /api/tenants CRUD + encrypted-credential coverage.

tenants.py had ZERO tests. Pins: CRUD + lifecycle round-trips against a
real TenantRepo/DB, the encrypt-before-persist contract (plaintext never
lands in a row or a response), MasterKeyMissing → actionable 503, and
resolver-bound /me isolation (a request bound to tenant A can only see A).

Handler-direct harness on the shared `db` fixture (real SQLite schema).
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
import pytest_asyncio
from fastapi import HTTPException

from app.api.tenants import (
    CreateTenantIn,
    CredentialsIn,
    create_tenant,
    deactivate,
    list_tenants,
    me,
    reactivate,
    set_credentials,
)
from app.db.repos.tenant_repo import TenantRepo
from app.modules.secrets_encryption import generate_master_key


def _request(repo=None, tenant_id: str = "default") -> SimpleNamespace:
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(tenant_repo=repo)),
        state=SimpleNamespace(tenant_id=tenant_id),
    )


@pytest_asyncio.fixture
async def repo(db) -> TenantRepo:
    return TenantRepo(db)


@pytest.fixture(autouse=True)
def _no_ambient_master_key(monkeypatch):
    monkeypatch.delenv("TRA_MASTER_KEY", raising=False)


# ─────────────────────────── list + create ───────────────────────────


@pytest.mark.asyncio
async def test_list_without_db_is_graceful():
    body = await list_tenants(_request(repo=None))
    assert body == {"status": "no_db", "items": []}


@pytest.mark.asyncio
async def test_create_then_list_round_trip(repo):
    body = await create_tenant(
        CreateTenantIn(id="acme", display_name="Acme Corp", plan="pro"),
        _request(repo),
    )
    assert body["ok"] is True
    assert body["id"] == "acme"
    assert body["active"] is True
    assert body["has_alpaca_credentials"] is False

    listed = await list_tenants(_request(repo))
    assert listed["status"] == "ok"
    ids = {t["id"] for t in listed["items"]}
    assert "acme" in ids


@pytest.mark.asyncio
async def test_create_duplicate_id_conflicts(repo):
    await create_tenant(CreateTenantIn(id="dup"), _request(repo))
    with pytest.raises(HTTPException) as exc:
        await create_tenant(CreateTenantIn(id="dup"), _request(repo))
    assert exc.value.status_code == 409


# ─────────────────────────── /me resolution ───────────────────────────


@pytest.mark.asyncio
async def test_me_states_fallback_unknown_ok(repo):
    # No repo wired → fallback.
    body = await me(_request(repo=None, tenant_id="t1"))
    assert body == {"tenant_id": "t1", "resolved": "fallback"}
    # Repo wired but tenant row missing → unknown (no invention).
    body = await me(_request(repo, tenant_id="ghost"))
    assert body["resolved"] == "unknown"
    # Row present → resolved ok with the serialized shape.
    await create_tenant(CreateTenantIn(id="t1"), _request(repo))
    body = await me(_request(repo, tenant_id="t1"))
    assert body["resolved"] == "ok"
    assert body["id"] == "t1"


@pytest.mark.asyncio
async def test_me_is_resolver_bound_not_cross_tenant(repo):
    """A request bound to tenant A must resolve A — never another row."""
    await create_tenant(CreateTenantIn(id="alice"), _request(repo))
    await create_tenant(CreateTenantIn(id="bob"), _request(repo))
    body = await me(_request(repo, tenant_id="alice"))
    assert body["id"] == "alice"
    assert "bob" not in json.dumps(body)


# ─────────────────────── credentials (encrypted) ───────────────────────


@pytest.mark.asyncio
async def test_set_credentials_404_for_unknown_tenant(repo, monkeypatch):
    monkeypatch.setenv("TRA_MASTER_KEY", generate_master_key())
    with pytest.raises(HTTPException) as exc:
        await set_credentials(
            "ghost", CredentialsIn(alpaca_key="PKX"), _request(repo)
        )
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_set_credentials_without_master_key_is_actionable_503(repo):
    await create_tenant(CreateTenantIn(id="t1"), _request(repo))
    with pytest.raises(HTTPException) as exc:
        await set_credentials(
            "t1", CredentialsIn(alpaca_key="PKPLAINTEXT"), _request(repo)
        )
    assert exc.value.status_code == 503
    detail = exc.value.detail
    assert detail["error"] == "master_key_missing"
    assert "TRA_MASTER_KEY" in detail["next_step"]


@pytest.mark.asyncio
async def test_credentials_are_encrypted_at_rest_and_never_echoed(
    repo, monkeypatch
):
    monkeypatch.setenv("TRA_MASTER_KEY", generate_master_key())
    await create_tenant(CreateTenantIn(id="t1"), _request(repo))
    plaintext_key = "PKPLAINTEXTKEY123456"
    plaintext_secret = "supersecretvalue7890"
    body = await set_credentials(
        "t1",
        CredentialsIn(alpaca_key=plaintext_key, alpaca_secret=plaintext_secret),
        _request(repo),
    )
    assert body == {"ok": True, "tenant_id": "t1"}

    # At rest: the row stores ciphertext envelopes, never the plaintext.
    row = await repo.get("t1")
    assert row.alpaca_key_encrypted and row.alpaca_key_encrypted != plaintext_key
    assert plaintext_key not in row.alpaca_key_encrypted
    assert plaintext_secret not in (row.alpaca_secret_encrypted or "")

    # On the wire: /me + list only expose has_* booleans — neither the
    # plaintext nor the ciphertext envelope leaks into any response.
    for response in (
        await me(_request(repo, tenant_id="t1")),
        await list_tenants(_request(repo)),
    ):
        serialized = json.dumps(response)
        assert plaintext_key not in serialized
        assert row.alpaca_key_encrypted not in serialized
    assert (await me(_request(repo, tenant_id="t1")))[
        "has_alpaca_credentials"
    ] is True


@pytest.mark.asyncio
async def test_has_alpaca_requires_both_key_and_secret(repo, monkeypatch):
    monkeypatch.setenv("TRA_MASTER_KEY", generate_master_key())
    await create_tenant(CreateTenantIn(id="t1"), _request(repo))
    await set_credentials(
        "t1", CredentialsIn(alpaca_key="PKONLYKEY123"), _request(repo)
    )
    body = await me(_request(repo, tenant_id="t1"))
    assert body["has_alpaca_credentials"] is False  # secret still missing


# ─────────────────────────── lifecycle ───────────────────────────


@pytest.mark.asyncio
async def test_deactivate_reactivate_round_trip(repo):
    await create_tenant(CreateTenantIn(id="t1"), _request(repo))
    body = await deactivate("t1", _request(repo))
    assert body["active"] is False
    row = await repo.get("t1")
    assert bool(row.active) is False
    body = await reactivate("t1", _request(repo))
    assert body["active"] is True
    assert bool((await repo.get("t1")).active) is True


@pytest.mark.asyncio
async def test_lifecycle_404_on_unknown_tenant(repo):
    for handler in (deactivate, reactivate):
        with pytest.raises(HTTPException) as exc:
            await handler("ghost", _request(repo))
        assert exc.value.status_code == 404
