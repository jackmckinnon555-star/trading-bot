"""counterfactual_forks — P.28.B2 forks track Tier-4 proposal verdicts.

Every operator-pending Tier-4 proposal can spawn a parallel "if approved"
timeline. The fork records what would have happened. After the configured
TTL (7 days default), it collapses with a verdict comparing canonical vs
counterfactual P&L.

Revision ID: 0013_counterfactual_forks
Revises: 0012_learning_snapshots
Create Date: 2026-05-01
"""
from __future__ import annotations
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0013_counterfactual_forks"
down_revision: Union[str, None] = "0012_learning_snapshots"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "counterfactual_forks",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("parent_review_id", sa.Integer(), nullable=True),
        sa.Column("strategy_id", sa.String(), nullable=False),
        sa.Column("proposal_kind", sa.String(), nullable=False),
        sa.Column("proposed_change_json", sa.JSON(), nullable=False),
        sa.Column("ts_started", sa.DateTime(), nullable=False),
        sa.Column("ts_collapsed", sa.DateTime(), nullable=True),
        sa.Column("operator_decision", sa.String(), nullable=True),
        sa.Column("canonical_pnl", sa.Float(), nullable=True),
        sa.Column("counterfactual_pnl", sa.Float(), nullable=True),
        sa.Column("delta", sa.Float(), nullable=True),
        sa.Column("n_canonical_trades", sa.Integer(), nullable=True),
        sa.Column("n_counterfactual_trades", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "proposal_kind IN ('PARAM_ADJUSTMENT','STRATEGY_DISABLE','STRATEGY_ENABLE')",
            name="ck_fork_proposal_kind",
        ),
        sa.CheckConstraint(
            "operator_decision IS NULL OR operator_decision IN ('APPROVED','REJECTED','EXPIRED')",
            name="ck_fork_operator_decision",
        ),
    )
    op.create_index(
        "idx_fork_active", "counterfactual_forks", ["ts_collapsed"]
    )
    op.create_index(
        "idx_fork_review", "counterfactual_forks", ["parent_review_id"]
    )
    op.create_index(
        "idx_fork_strategy_started",
        "counterfactual_forks",
        ["strategy_id", "ts_started"],
    )


def downgrade() -> None:
    op.drop_index("idx_fork_strategy_started", table_name="counterfactual_forks")
    op.drop_index("idx_fork_review", table_name="counterfactual_forks")
    op.drop_index("idx_fork_active", table_name="counterfactual_forks")
    op.drop_table("counterfactual_forks")
