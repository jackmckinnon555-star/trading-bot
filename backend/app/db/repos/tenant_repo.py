"""TenantRepo — CRUD on the existing `tenants` table (P.F.1).

Single-operator mode runs with one tenant `id='default'`. SaaS mode
(P.F) adds one row per paid seat.

The repo is *only* responsible for storage. Encryption / decryption of
the per-tenant credential blobs lives in `app.modules.secrets.encryption`
and is applied by the layer above this (e.g. `tenant_resolver`).
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import desc, select, update

from app.db.models import TenantModel


class TenantRepo:
    def __init__(self, db) -> None:
        self.db = db

    # ─────────────────────── create / read ───────────────────────

    async def get(self, tenant_id: str) -> TenantModel | None:
        async with self.db.session() as s:
            r = await s.execute(
                select(TenantModel).where(TenantModel.id == tenant_id)
            )
            return r.scalar_one_or_none()

    async def list_all(
        self, *, active_only: bool = True
    ) -> list[TenantModel]:
        async with self.db.session() as s:
            stmt = select(TenantModel).order_by(desc(TenantModel.created_at))
            if active_only:
                stmt = stmt.where(TenantModel.active.is_(True))
            r = await s.execute(stmt)
            return list(r.scalars().all())

    async def create(
        self,
        *,
        tenant_id: str,
        display_name: str | None = None,
        plan: str = "free",
        metadata: dict[str, Any] | None = None,
    ) -> TenantModel:
        async with self.db.session() as s:
            row = TenantModel(
                id=tenant_id,
                display_name=display_name,
                plan=plan,
                metadata_json=metadata or {},
            )
            s.add(row)
            await s.commit()
            await s.refresh(row)
            return row

    async def upsert_default(self) -> TenantModel:
        """Idempotent — used at boot to ensure tenant 'default' exists."""
        existing = await self.get("default")
        if existing is not None:
            return existing
        return await self.create(
            tenant_id="default",
            display_name="Default",
            plan="free",
        )

    # ─────────────────────── credential set / clear ───────────────────────

    async def set_credentials(
        self,
        tenant_id: str,
        *,
        alpaca_key_encrypted: str | None = None,
        alpaca_secret_encrypted: str | None = None,
        anthropic_key_encrypted: str | None = None,
        finnhub_key_encrypted: str | None = None,
        alpaca_paper: bool | None = None,
    ) -> bool:
        """Update encrypted credential columns. Returns True on update.

        Caller is responsible for encrypting the values BEFORE calling this.
        Pass None to leave a column unchanged; pass an empty string to clear.
        """
        async with self.db.session() as s:
            row = await s.get(TenantModel, tenant_id)
            if row is None:
                return False
            if alpaca_key_encrypted is not None:
                row.alpaca_key_encrypted = alpaca_key_encrypted or None
            if alpaca_secret_encrypted is not None:
                row.alpaca_secret_encrypted = alpaca_secret_encrypted or None
            if anthropic_key_encrypted is not None:
                row.anthropic_key_encrypted = anthropic_key_encrypted or None
            if finnhub_key_encrypted is not None:
                row.finnhub_key_encrypted = finnhub_key_encrypted or None
            if alpaca_paper is not None:
                row.alpaca_paper = bool(alpaca_paper)
            await s.commit()
            return True

    # ─────────────────────── lifecycle ───────────────────────

    async def deactivate(self, tenant_id: str) -> bool:
        async with self.db.session() as s:
            r = await s.execute(
                update(TenantModel)
                .where(TenantModel.id == tenant_id)
                .values(active=False)
            )
            await s.commit()
            return (r.rowcount or 0) > 0

    async def reactivate(self, tenant_id: str) -> bool:
        async with self.db.session() as s:
            r = await s.execute(
                update(TenantModel)
                .where(TenantModel.id == tenant_id)
                .values(active=True)
            )
            await s.commit()
            return (r.rowcount or 0) > 0

    async def update_plan(self, tenant_id: str, plan: str) -> bool:
        async with self.db.session() as s:
            r = await s.execute(
                update(TenantModel)
                .where(TenantModel.id == tenant_id)
                .values(plan=plan)
            )
            await s.commit()
            return (r.rowcount or 0) > 0
