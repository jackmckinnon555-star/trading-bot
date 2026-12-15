"""self-refine + Tier-4 LLM critique routing

Per pivot plan §P.26.SUPERSEDED.3 / §P.26 (four-tier learning
architecture). Adds a `proposal_type` column to `pending_review` so
the same HITL queue can carry both:

  * existing `TRADE` rows (HITL-gated trade proposals from
    LlmEventStrategy and friends — schema unchanged)
  * new `PARAM_ADJUSTMENT` rows (Tier-4 Claude meta-critique
    proposes "lower MOMENTUM_V2.max_spread_bps from 8.0 to 7.2";
    operator approves before any param applies)
  * new `STRATEGY_DISABLE` rows (Tier-4 proposes to disable a
    decayed strategy; operator approves)
  * new `STRATEGY_ENABLE` rows (Tier-4 proposes re-enabling a
    previously decayed strategy that has recovered; operator
    approves)

Schema:
  - proposal_type  STRING  NOT NULL  default 'TRADE'

Idempotent on fresh installs (column has server_default='TRADE'). Non-
trade rows write their full payload into the existing
`extra_json` JSON column — no per-type schema needed.

Existing trade rows retain `proposal_type='TRADE'`. Existing
queries/filters that don't know about the column work unchanged.

The original `side IN ('BUY','SELL')` and `symbol NOT NULL`
constraints stay — `PendingReviewRepo.create_param_adjustment()`
synthesises placeholder values (side='BUY', symbol='*') for non-trade
rows so we don't have to drop and recreate the table on SQLite.

Revision ID: 0011_self_refine
Revises: 0010_trade_notes
Create Date: 2026-04-30
"""
from __future__ import annotations
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0011_self_refine"
down_revision: Union[str, None] = "0010_trade_notes"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("pending_review") as batch_op:
        batch_op.add_column(
            sa.Column(
                "proposal_type",
                sa.String(),
                nullable=False,
                server_default="TRADE",
            ),
        )
    op.create_index(
        "idx_pending_review_type_decision",
        "pending_review",
        ["proposal_type", "decision"],
    )


def downgrade() -> None:
    op.drop_index(
        "idx_pending_review_type_decision", table_name="pending_review"
    )
    with op.batch_alter_table("pending_review") as batch_op:
        batch_op.drop_column("proposal_type")
