"""trade notes — operator-facing journal annotations on closed trades

Per pivot plan §P.24.2 / §P.24.3 (gap U3). Adds a single nullable text
column to `trades` so the operator can annotate any trade retrospectively
("FOMC pre-drift entry", "fired during Powell speech", etc.). Notes show
in the TradeChartModal under the chart and are persisted on the trade
row itself — no separate journal table needed.

Schema:
  - note  TEXT  NULL  default NULL

Idempotent on fresh installs (column has nullable=True, server_default
NULL). Existing trades remain unannotated until the operator types
something.

Revision ID: 0010_trade_notes
Revises: 0009_pending_review
Create Date: 2026-04-30
"""
from __future__ import annotations
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0010_trade_notes"
down_revision: Union[str, None] = "0009_pending_review"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("trades") as batch_op:
        batch_op.add_column(
            sa.Column("note", sa.Text(), nullable=True, server_default=None),
        )


def downgrade() -> None:
    with op.batch_alter_table("trades") as batch_op:
        batch_op.drop_column("note")
