"""Tenant CRUD + per-tenant credential management API (P.F).

Endpoints:

  GET   /api/tenants                          → list all tenants
  GET   /api/tenants/me                       → current resolved tenant
  POST  /api/tenants                          → create a new tenant
  POST  /api/tenants/{id}/credentials         → set encrypted credentials
  POST  /api/tenants/{id}/deactivate          → soft-delete (keeps history)
  POST  /api/tenants/{id}/reactivate

The credential setter encrypts via `secrets_encryption.encrypt` before
persisting. The DB never stores plaintext.

For now this API is gated only by the resolver-bound tenant header.
Full auth (JWT) is P.F+ work.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.db.repos.tenant_repo import TenantRepo
from app.middleware.tenant_resolver import current_tenant_id
from app.modules import secrets_encryption

router = APIRouter(prefix="/api/tenants", tags=["tenants"])


def _repo(request: Request) -> TenantRepo | None:
    return getattr(request.app.state, "tenant_repo", None)


# ─────────────────────── responses ───────────────────────


class TenantOut(BaseModel):
    id: str
    display_name: str | None
    plan: str
    active: bool
    alpaca_paper: bool
    has_alpaca_credentials: bool
    has_anthropic_credentials: bool
    has_finnhub_credentials: bool
    created_at: str | None


def _serialize(row) -> TenantOut:
    return TenantOut(
        id=row.id,
        display_name=row.display_name,
        plan=row.plan,
        active=bool(row.active),
        alpaca_paper=bool(row.alpaca_paper),
        has_alpaca_credentials=bool(
            row.alpaca_key_encrypted and row.alpaca_secret_encrypted
        ),
        has_anthropic_credentials=bool(row.anthropic_key_encrypted),
        has_finnhub_credentials=bool(row.finnhub_key_encrypted),
        created_at=row.created_at.isoformat() if row.created_at else None,
    )


# ─────────────────────── GET ───────────────────────


@router.get("")
async def list_tenants(request: Request) -> dict[str, Any]:
    repo = _repo(request)
    if repo is None:
        return {"status": "no_db", "items": []}
    rows = await repo.list_all(active_only=False)
    return {
        "status": "ok",
        "items": [_serialize(r).model_dump() for r in rows],
    }


@router.get("/me")
async def me(request: Request) -> dict[str, Any]:
    repo = _repo(request)
    tenant_id = current_tenant_id(request)
    if repo is None:
        return {"tenant_id": tenant_id, "resolved": "fallback"}
    row = await repo.get(tenant_id)
    if row is None:
        return {"tenant_id": tenant_id, "resolved": "unknown"}
    return {
        "tenant_id": tenant_id,
        "resolved": "ok",
        **_serialize(row).model_dump(),
    }


# ─────────────────────── POST create ───────────────────────


class CreateTenantIn(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    display_name: str | None = Field(default=None, max_length=200)
    plan: str = Field(default="free", max_length=40)


@router.post("")
async def create_tenant(
    body: CreateTenantIn, request: Request
) -> dict[str, Any]:
    repo = _repo(request)
    if repo is None:
        raise HTTPException(status_code=503, detail="db not wired")
    existing = await repo.get(body.id)
    if existing is not None:
        raise HTTPException(
            status_code=409,
            detail={"error": "tenant_exists", "id": body.id},
        )
    row = await repo.create(
        tenant_id=body.id,
        display_name=body.display_name,
        plan=body.plan,
    )
    return {"ok": True, **_serialize(row).model_dump()}


# ─────────────────────── POST credentials ───────────────────────


class CredentialsIn(BaseModel):
    """All fields optional. Pass plaintext; the API encrypts before storage.
    Pass empty string to clear a credential. Pass None to leave unchanged."""
    alpaca_key: str | None = None
    alpaca_secret: str | None = None
    anthropic_key: str | None = None
    finnhub_key: str | None = None
    alpaca_paper: bool | None = None


@router.post("/{tenant_id}/credentials")
async def set_credentials(
    tenant_id: str, body: CredentialsIn, request: Request
) -> dict[str, Any]:
    repo = _repo(request)
    if repo is None:
        raise HTTPException(status_code=503, detail="db not wired")
    row = await repo.get(tenant_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"tenant {tenant_id} not found")

    try:
        ok = await repo.set_credentials(
            tenant_id,
            alpaca_key_encrypted=secrets_encryption.encrypt_optional(body.alpaca_key),
            alpaca_secret_encrypted=secrets_encryption.encrypt_optional(body.alpaca_secret),
            anthropic_key_encrypted=secrets_encryption.encrypt_optional(body.anthropic_key),
            finnhub_key_encrypted=secrets_encryption.encrypt_optional(body.finnhub_key),
            alpaca_paper=body.alpaca_paper,
        )
    except secrets_encryption.MasterKeyMissing as e:
        raise HTTPException(
            status_code=503,
            detail={
                "error": "master_key_missing",
                "msg": str(e),
                "next_step": (
                    "Set TRA_MASTER_KEY env var to a 32-byte hex value. "
                    "Generate via: python -c 'from app.modules.secrets_encryption import generate_master_key; print(generate_master_key())'"
                ),
            },
        )
    if not ok:
        raise HTTPException(status_code=404, detail=f"tenant {tenant_id} not found")
    return {"ok": True, "tenant_id": tenant_id}


# ─────────────────────── POST lifecycle ───────────────────────


@router.post("/{tenant_id}/deactivate")
async def deactivate(tenant_id: str, request: Request) -> dict[str, Any]:
    repo = _repo(request)
    if repo is None:
        raise HTTPException(status_code=503, detail="db not wired")
    ok = await repo.deactivate(tenant_id)
    if not ok:
        raise HTTPException(status_code=404, detail=f"tenant {tenant_id} not found")
    return {"ok": True, "tenant_id": tenant_id, "active": False}


@router.post("/{tenant_id}/reactivate")
async def reactivate(tenant_id: str, request: Request) -> dict[str, Any]:
    repo = _repo(request)
    if repo is None:
        raise HTTPException(status_code=503, detail="db not wired")
    ok = await repo.reactivate(tenant_id)
    if not ok:
        raise HTTPException(status_code=404, detail=f"tenant {tenant_id} not found")
    return {"ok": True, "tenant_id": tenant_id, "active": True}
