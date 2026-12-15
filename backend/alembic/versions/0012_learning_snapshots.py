"""learning_state_snapshots — time-machine support (P.27.A)

Per pivot plan §P.27.5. Stores a periodic dump of the bot's learning
state so the operator can ask "show me bot state at 14:30 ET
yesterday" and get a deterministic snapshot.

Each row carries:
  - ts                    when the snapshot was taken (UTC)
  - kind                  what was snapshotted: 'engine_state' (full
                          key/value dump) | 'factor_ic' | 'tunable_params'
  - payload_json          the snapshotted blob
  - source                'periodic' (cron) | 'manual' (operator) |
                          'pre_apply' (pre-write safety snapshot)

Snapshot cadence (lifespan periodic task):
  - every 30 minutes during RTH (09:30-16:00 ET)
  - once at EOD (16:05 ET)
  - on operator-triggered "force snapshot" via API

Retention:
  - 90 days at 30-minute granularity
  - 1 year at daily granularity (lifecycle thinning is its own task)
  - then drop

Indexes:
  - ts DESC  (fast "latest snapshot before T" lookup)
  - (kind, ts DESC)  (per-kind history queries)

Revision ID: 0012_learning_snapshots
Revises: 0011_self_refine
Create Date: 2026-04-30
"""
from __future__ import annotations
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0012_learning_snapshots"
down_revision: Union[str, None] = "0011_self_refine"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "learning_state_snapshots",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "ts",
            sa.DateTime(),
            nullable=False,
            server_default=sa.func.current_timestamp(),
        ),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("payload_json", sa.JSON(), nullable=True),
        sa.Column(
            "source",
            sa.String(),
            nullable=False,
            server_default="periodic",
        ),
        sa.CheckConstraint(
            "kind IN ('engine_state','factor_ic','tunable_params','full')",
            name="ck_snapshot_kind",
        ),
        sa.CheckConstraint(
            "source IN ('periodic','manual','pre_apply','eod')",
            name="ck_snapshot_source",
        ),
    )
    op.create_index(
        "idx_snapshots_ts", "learning_state_snapshots", [sa.text("ts DESC")]
    )
    op.create_index(
        "idx_snapshots_kind_ts",
        "learning_state_snapshots",
        ["kind", sa.text("ts DESC")],
    )


def downgrade() -> None:
    op.drop_index(
        "idx_snapshots_kind_ts", table_name="learning_state_snapshots"
    )
    op.drop_index("idx_snapshots_ts", table_name="learning_state_snapshots")
    op.drop_table("learning_state_snapshots")
