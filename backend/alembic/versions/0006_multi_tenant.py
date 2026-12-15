"""multi-tenant — add tenant_id to every table + create tenants table

Per pivot plan §P.A.6 / §P.2.3.

Adds `tenant_id TEXT NOT NULL DEFAULT 'default'` to every domain table.
Existing rows get tenant 'default'. Single-operator mode runs as one
tenant; SaaS mode (P.F) creates one row per paying seat.

`engine_state` gets a composite primary key (tenant_id, key) so each
tenant has independent durable state.

`audit_log` gets `tenant_id` so multi-tenant chains are independent.

A new `tenants` table holds per-tenant metadata + encrypted broker keys
(P.F populates the encrypted columns).

Revision ID: 0006_multi_tenant
Revises: 0001_baseline
Create Date: 2026-04-26
"""
from __future__ import annotations
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0006_multi_tenant"
down_revision: Union[str, None] = "0001_baseline"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Tables that get a `tenant_id` column added in-place.
SIMPLE_TENANT_TABLES = (
    "trades",
    "signals",
    "regime_history",
    "optimizer_runs",
    "optimizer_params_history",
    "evolution_generations",
    "overrides",
    "daily_reports",
    "equity_curve_snapshots",
    "slippage_log",
    "universe_snapshots",
    "bot_logs",
    "news_cache",
    "factor_ic_snapshots",
    "audit_log",
)

# `engine_state` is special: PK changes from (key) to (tenant_id, key).


def upgrade() -> None:
    # 1. tenants table — new.
    op.create_table(
        "tenants",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("display_name", sa.String(), nullable=True),
        sa.Column(
            "plan",
            sa.String(),
            nullable=False,
            server_default="free",
        ),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.current_timestamp()),
        sa.Column("alpaca_key_encrypted", sa.Text(), nullable=True),
        sa.Column("alpaca_secret_encrypted", sa.Text(), nullable=True),
        sa.Column("anthropic_key_encrypted", sa.Text(), nullable=True),
        sa.Column("finnhub_key_encrypted", sa.Text(), nullable=True),
        sa.Column("alpaca_paper", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("metadata_json", sa.JSON(), nullable=True),
    )

    # Seed default tenant so existing rows reference a real row.
    op.bulk_insert(
        sa.table(
            "tenants",
            sa.column("id", sa.String()),
            sa.column("display_name", sa.String()),
            sa.column("plan", sa.String()),
            sa.column("alpaca_paper", sa.Boolean()),
            sa.column("active", sa.Boolean()),
        ),
        [
            {
                "id": "default",
                "display_name": "Default Operator",
                "plan": "self_hosted",
                "alpaca_paper": True,
                "active": True,
            }
        ],
    )

    # 2. Add `tenant_id` to domain tables.
    for tbl in SIMPLE_TENANT_TABLES:
        with op.batch_alter_table(tbl, schema=None) as batch:
            batch.add_column(
                sa.Column(
                    "tenant_id",
                    sa.String(),
                    nullable=False,
                    server_default="default",
                )
            )
            batch.create_index(f"idx_{tbl}_tenant", ["tenant_id"])

    # 3. engine_state — composite PK (tenant_id, key).
    # SQLite has no-name PKs by default, so dropping `pk_engine_state` by
    # name fails. Cleanest path: drop + recreate the table with the new
    # composite PK. engine_state holds restart-durable JSON values that
    # the app re-populates from app.state on next start, so dropping is
    # safe.
    op.drop_table("engine_state")
    op.create_table(
        "engine_state",
        sa.Column(
            "tenant_id",
            sa.String(),
            nullable=False,
            server_default="default",
        ),
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("value_json", sa.JSON(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            server_default=sa.func.current_timestamp(),
        ),
        sa.PrimaryKeyConstraint("tenant_id", "key", name="pk_engine_state"),
    )


def downgrade() -> None:
    # Remove tenant_id from engine_state and restore single-column PK.
    op.drop_table("engine_state")
    op.create_table(
        "engine_state",
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("value_json", sa.JSON(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            server_default=sa.func.current_timestamp(),
        ),
        sa.PrimaryKeyConstraint("key", name="pk_engine_state"),
    )

    for tbl in SIMPLE_TENANT_TABLES:
        with op.batch_alter_table(tbl, schema=None) as batch:
            batch.drop_index(f"idx_{tbl}_tenant")
            batch.drop_column("tenant_id")

    op.drop_table("tenants")
