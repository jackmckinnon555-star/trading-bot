"""freeze_windows — P.28.C4 operator-declared param freezes.

Lets the operator pin a strategy or specific param so Tier 2/4 don't
auto-tune during a date range (e.g. don't tune CALENDAR_SEASONALITY
before next FOMC week).

Revision ID: 0014_freeze_windows
Revises: 0013_counterfactual_forks
Create Date: 2026-05-01
"""
from __future__ import annotations
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0014_freeze_windows"
down_revision: Union[str, None] = "0013_counterfactual_forks"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "freeze_windows",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("strategy_id", sa.String(), nullable=True),  # NULL = global
        sa.Column("param", sa.String(), nullable=True),         # NULL = whole strategy
        sa.Column("from_iso", sa.String(), nullable=False),
        sa.Column("until_iso", sa.String(), nullable=False),
        sa.Column("reason", sa.String(), nullable=True),
        sa.Column("by", sa.String(), nullable=False, server_default="operator"),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.func.current_timestamp(),
        ),
    )
    op.create_index(
        "idx_freeze_strat_param", "freeze_windows", ["strategy_id", "param"]
    )
    op.create_index("idx_freeze_until", "freeze_windows", ["until_iso"])


def downgrade() -> None:
    op.drop_index("idx_freeze_until", table_name="freeze_windows")
    op.drop_index("idx_freeze_strat_param", table_name="freeze_windows")
    op.drop_table("freeze_windows")
