"""conviction_snapshots — P.63.A

Time-series of the conviction evaluator's per-strategy snapshot
({n, expectancy, sharpe, source, status, proven}) written once per
scored strategy per ~6h eval cycle, so the operator can see WHEN a
strategy graduated/demoted and HOW its realized stats trended.

Needed as a migration for the clean migrate-from-head path; the
bootstrap schema reconciler ALSO create_all's the table additively on
existing installs, so upgrading operators gain it on next boot.

Revision ID: 0022_conviction_snapshots
Revises: 0021_equity_account_equity
Create Date: 2026-06-29
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0022_conviction_snapshots"
down_revision: Union[str, None] = "0021_equity_account_equity"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(name: str) -> bool:
    bind = op.get_bind()
    return sa.inspect(bind).has_table(name)


def upgrade() -> None:
    # Idempotent: the bootstrap reconciler may have already created it.
    if _has_table("conviction_snapshots"):
        return
    op.create_table(
        "conviction_snapshots",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("tenant_id", sa.String(), nullable=False, server_default="default"),
        sa.Column("strategy_id", sa.String(), nullable=False),
        sa.Column(
            "ts", sa.DateTime(), nullable=False,
            server_default=sa.func.current_timestamp(),
        ),
        sa.Column("n", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("expectancy", sa.Float(), nullable=True),
        sa.Column("sharpe", sa.Float(), nullable=True),
        sa.Column("source", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("proven", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_index(
        "idx_conviction_snap_strategy",
        "conviction_snapshots",
        ["tenant_id", "strategy_id", "ts"],
    )


def downgrade() -> None:
    op.drop_index("idx_conviction_snap_strategy", table_name="conviction_snapshots")
    op.drop_table("conviction_snapshots")
