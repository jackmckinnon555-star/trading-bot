"""TenantRepo unit tests (P.F.1)."""
from __future__ import annotations
from pathlib import Path

import pytest
import pytest_asyncio

from app.db.models import Base
from app.db.repos.tenant_repo import TenantRepo
from app.db.session import Database


@pytest_asyncio.fixture
async def db(tmp_path: Path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'tenant.db'}"
    d = await Database.connect(url)
    await d.run_pragmas()
    async with d.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield d
    await d.close()


# ─────────────────────── upsert default ───────────────────────


@pytest.mark.asyncio
async def test_upsert_default_idempotent(db):
    repo = TenantRepo(db)
    a = await repo.upsert_default()
    b = await repo.upsert_default()
    assert a.id == "default"
    assert b.id == "default"


# ─────────────────────── create / get / list ───────────────────────


@pytest.mark.asyncio
async def test_create_and_get_returns_row(db):
    repo = TenantRepo(db)
    row = await repo.create(
        tenant_id="acme", display_name="Acme Corp", plan="paid"
    )
    assert row.id == "acme"
    fetched = await repo.get("acme")
    assert fetched is not None and fetched.display_name == "Acme Corp"


@pytest.mark.asyncio
async def test_get_unknown_returns_none(db):
    repo = TenantRepo(db)
    assert await repo.get("does-not-exist") is None


@pytest.mark.asyncio
async def test_list_all_filters_active(db):
    repo = TenantRepo(db)
    await repo.create(tenant_id="a", plan="free")
    await repo.create(tenant_id="b", plan="paid")
    await repo.deactivate("a")

    active_only = await repo.list_all(active_only=True)
    all_rows = await repo.list_all(active_only=False)

    active_ids = {r.id for r in active_only}
    all_ids = {r.id for r in all_rows}
    assert "a" not in active_ids
    assert "b" in active_ids
    assert "a" in all_ids and "b" in all_ids


# ─────────────────────── set_credentials ───────────────────────


@pytest.mark.asyncio
async def test_set_credentials_updates_only_passed_fields(db):
    repo = TenantRepo(db)
    await repo.create(tenant_id="t1")

    await repo.set_credentials(
        "t1",
        alpaca_key_encrypted="env:nonce:ct",
        alpaca_secret_encrypted="env:nonce:ct2",
    )
    row = await repo.get("t1")
    assert row.alpaca_key_encrypted == "env:nonce:ct"
    assert row.alpaca_secret_encrypted == "env:nonce:ct2"
    assert row.anthropic_key_encrypted is None  # untouched

    # Update only anthropic; alpaca unchanged.
    await repo.set_credentials(
        "t1",
        anthropic_key_encrypted="env:nonce:ct3",
    )
    row = await repo.get("t1")
    assert row.alpaca_key_encrypted == "env:nonce:ct"  # preserved
    assert row.anthropic_key_encrypted == "env:nonce:ct3"


@pytest.mark.asyncio
async def test_set_credentials_empty_string_clears(db):
    repo = TenantRepo(db)
    await repo.create(tenant_id="t1")
    await repo.set_credentials("t1", alpaca_key_encrypted="env:nonce:ct")
    await repo.set_credentials("t1", alpaca_key_encrypted="")
    row = await repo.get("t1")
    assert row.alpaca_key_encrypted is None


@pytest.mark.asyncio
async def test_set_credentials_unknown_returns_false(db):
    repo = TenantRepo(db)
    ok = await repo.set_credentials(
        "ghost", alpaca_key_encrypted="env:nonce:ct"
    )
    assert ok is False


# ─────────────────────── lifecycle ───────────────────────


@pytest.mark.asyncio
async def test_deactivate_then_reactivate(db):
    repo = TenantRepo(db)
    await repo.create(tenant_id="t1")
    assert await repo.deactivate("t1") is True
    row = await repo.get("t1")
    assert row.active is False
    assert await repo.reactivate("t1") is True
    row = await repo.get("t1")
    assert row.active is True


@pytest.mark.asyncio
async def test_update_plan_changes_field(db):
    repo = TenantRepo(db)
    await repo.create(tenant_id="t1", plan="free")
    assert await repo.update_plan("t1", "paid") is True
    row = await repo.get("t1")
    assert row.plan == "paid"


@pytest.mark.asyncio
async def test_update_plan_unknown_returns_false(db):
    repo = TenantRepo(db)
    assert await repo.update_plan("ghost", "paid") is False
