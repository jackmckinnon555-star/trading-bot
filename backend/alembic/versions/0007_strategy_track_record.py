"""strategy_track_record + strategy_runs tables

Per pivot plan §P.B.6.

`strategy_runs` records every (tenant_id, strategy_id) lifecycle transition
(register / start / disable / enable / unregister).

`strategy_track_record` is the per-strategy nightly snapshot the
SleeveAllocator + UI consume. One row per (tenant_id, strategy_id, snapshot_at).

Revision ID: 0007_strategy_track_record
Revises: 0006_multi_tenant
Create Date: 2026-04-26
"""
from __future__ import annotations
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0007_strategy_track_record"
down_revision: Union[str, None] = "0006_multi_tenant"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "strategy_runs",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("tenant_id", sa.String(), nullable=False, server_default="default"),
        sa.Column("strategy_id", sa.String(), nullable=False),
        sa.Column("event", sa.String(), nullable=False),  # REGISTERED/STARTED/DISABLED/...
        sa.Column("ts", sa.DateTime(), nullable=False, server_default=sa.func.current_timestamp()),
        sa.Column("payload_json", sa.JSON(), nullable=True),
    )
    op.create_index(
        "idx_strategy_runs_tenant_strategy",
        "strategy_runs",
        ["tenant_id", "strategy_id"],
    )
    op.create_index("idx_strategy_runs_ts", "strategy_runs", ["ts"])

    op.create_table(
        "strategy_track_record",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("tenant_id", sa.String(), nullable=False, server_default="default"),
        sa.Column("strategy_id", sa.String(), nullable=False),
        sa.Column("snapshot_at", sa.DateTime(), nullable=False, server_default=sa.func.current_timestamp()),
        sa.Column("n_trades", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("wins", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("losses", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("win_rate", sa.Float(), nullable=True),
        sa.Column("total_pnl", sa.Float(), nullable=True),
        sa.Column("realized_pnl", sa.Float(), nullable=True),
        sa.Column("unrealized_pnl", sa.Float(), nullable=True),
        sa.Column("sharpe", sa.Float(), nullable=True),
        sa.Column("sortino", sa.Float(), nullable=True),
        sa.Column("profit_factor", sa.Float(), nullable=True),
        sa.Column("max_drawdown_pct", sa.Float(), nullable=True),
        sa.Column("rolling_30d_pnl", sa.Float(), nullable=True),
        sa.Column("ic_score", sa.Float(), nullable=True),  # rolling IC if applicable
        sa.Column("sleeve_pct", sa.Float(), nullable=True),
        sa.Column("metadata_json", sa.JSON(), nullable=True),
    )
    op.create_index(
        "idx_strategy_tr_tenant_strategy",
        "strategy_track_record",
        ["tenant_id", "strategy_id"],
    )
    op.create_index(
        "idx_strategy_tr_snapshot",
        "strategy_track_record",
        ["snapshot_at"],
    )


def downgrade() -> None:
    op.drop_index("idx_strategy_tr_snapshot", table_name="strategy_track_record")
    op.drop_index("idx_strategy_tr_tenant_strategy", table_name="strategy_track_record")
    op.drop_table("strategy_track_record")
    op.drop_index("idx_strategy_runs_ts", table_name="strategy_runs")
    op.drop_index("idx_strategy_runs_tenant_strategy", table_name="strategy_runs")
    op.drop_table("strategy_runs")
