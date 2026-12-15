"""baseline — P.41.H parallel virtual book per strategy.

A background subsystem that runs every registered strategy on a virtual
book regardless of the primary mode. Three tables:
  * baseline_books     — one open row per (tenant, strategy)
  * baseline_trades    — mirror of `trades` schema + book_id FK
  * baseline_reports   — one row per (tenant, iso_week) generated report

Trade flow is isolated from the real `trades` table so baseline trades
never pollute the primary book's analytics, audit chain, or learning
state.

Revision ID: 0017_baseline
Revises: 0016_agent_inbox
Create Date: 2026-05-08
"""
from __future__ import annotations
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0017_baseline"
down_revision: Union[str, None] = "0016_agent_inbox"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ─── baseline_books ──────────────────────────────────────────────
    op.create_table(
        "baseline_books",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "tenant_id", sa.String(), nullable=False, server_default="default",
        ),
        sa.Column("strategy_id", sa.String(), nullable=False),
        sa.Column("starting_equity", sa.Float(), nullable=False),
        sa.Column("current_equity", sa.Float(), nullable=False),
        sa.Column(
            "opened_at", sa.DateTime(), nullable=False,
            server_default=sa.func.current_timestamp(),
        ),
        sa.Column("closed_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint(
            "tenant_id", "strategy_id", "opened_at",
            name="uq_baseline_books_tenant_strat_opened",
        ),
    )
    op.create_index(
        "idx_baseline_books_strategy",
        "baseline_books",
        ["strategy_id"],
    )
    op.create_index(
        "idx_baseline_books_open",
        "baseline_books",
        ["closed_at"],
    )

    # ─── baseline_trades ─────────────────────────────────────────────
    op.create_table(
        "baseline_trades",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "tenant_id", sa.String(), nullable=False, server_default="default",
        ),
        sa.Column(
            "book_id", sa.Integer(), nullable=False,
        ),
        sa.Column("strategy_id", sa.String(), nullable=False),
        sa.Column("symbol", sa.String(), nullable=False),
        sa.Column("side", sa.String(), nullable=False),
        sa.Column("entry_time", sa.DateTime(), nullable=False),
        sa.Column("entry_price", sa.Float(), nullable=False),
        sa.Column("exit_time", sa.DateTime(), nullable=True),
        sa.Column("exit_price", sa.Float(), nullable=True),
        sa.Column("qty", sa.Integer(), nullable=False),
        sa.Column("pnl", sa.Float(), nullable=True),
        sa.Column("pnl_pct", sa.Float(), nullable=True),
        sa.Column("reason", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("expected_edge_dollars", sa.Float(), nullable=True),
        sa.Column("expected_costs_dollars", sa.Float(), nullable=True),
        sa.Column("cost_drag_bps", sa.Float(), nullable=True),
        sa.Column("regime_at_entry", sa.String(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(),
            server_default=sa.func.current_timestamp(),
        ),
        sa.ForeignKeyConstraint(
            ["book_id"], ["baseline_books.id"],
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "side IN ('BUY','SELL')", name="ck_baseline_trades_side",
        ),
        sa.CheckConstraint(
            "status IN ('OPEN','CLOSED','CANCELED')",
            name="ck_baseline_trades_status",
        ),
    )
    op.create_index(
        "idx_baseline_trades_book_entry",
        "baseline_trades",
        ["book_id", "entry_time"],
    )
    op.create_index(
        "idx_baseline_trades_strategy_entry",
        "baseline_trades",
        ["strategy_id", "entry_time"],
    )
    op.create_index(
        "idx_baseline_trades_status",
        "baseline_trades",
        ["status"],
    )

    # ─── baseline_reports ────────────────────────────────────────────
    op.create_table(
        "baseline_reports",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "tenant_id", sa.String(), nullable=False, server_default="default",
        ),
        sa.Column("iso_week", sa.String(), nullable=False),
        sa.Column("week_start", sa.Date(), nullable=False),
        sa.Column("week_end", sa.Date(), nullable=False),
        sa.Column(
            "generated_at", sa.DateTime(), nullable=False,
            server_default=sa.func.current_timestamp(),
        ),
        sa.Column("payload_json", sa.Text(), nullable=False),
        sa.Column("narrative_md", sa.Text(), nullable=True),
        sa.UniqueConstraint(
            "tenant_id", "iso_week", name="uq_baseline_reports_tenant_week",
        ),
    )
    op.create_index(
        "idx_baseline_reports_week",
        "baseline_reports",
        ["iso_week"],
    )


def downgrade() -> None:
    op.drop_index("idx_baseline_reports_week", table_name="baseline_reports")
    op.drop_table("baseline_reports")
    op.drop_index("idx_baseline_trades_status", table_name="baseline_trades")
    op.drop_index(
        "idx_baseline_trades_strategy_entry", table_name="baseline_trades",
    )
    op.drop_index(
        "idx_baseline_trades_book_entry", table_name="baseline_trades",
    )
    op.drop_table("baseline_trades")
    op.drop_index("idx_baseline_books_open", table_name="baseline_books")
    op.drop_index(
        "idx_baseline_books_strategy", table_name="baseline_books",
    )
    op.drop_table("baseline_books")
