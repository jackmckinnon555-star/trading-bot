"""risk_breaches — queryable record of every risk-tier change

Per the daily-routine plan. The DailyLossBreaker already audits KILL_24H /
KILL_7D events via `audit_logger.record(action="DAILY_LOSS_KILL_*")`, but
WARN / PAUSE / FLATTEN tier changes go to log + notifier only, and the
DrawdownThrottle's tier transitions are buried in `engine_state`. Querying
either for a daily window is awkward.

This table is the canonical, time-indexed record of every breach event so
the daily report can do `SELECT * FROM risk_breaches WHERE breach_ts
BETWEEN ?` and render an "Alerts" section without re-parsing audit JSON.

Schema:
  - id                 autoinc PK
  - tenant_id          default 'default'
  - breach_ts          when the breach fired (UTC)
  - breach_type        'daily_loss' | 'drawdown' | 'concentration' | 'other'
  - tier               'WARN' | 'PAUSE' | 'FLATTEN' | 'KILL_24H' | 'KILL_7D' | other
  - limit_value        the threshold that was crossed (e.g. -0.05)
  - current_value      observed value at breach time (e.g. -0.061)
  - action_taken       comma-joined `actions` list from the breaker
  - strategy_id        nullable; populated when breach is strategy-scoped
  - payload_json       full breaker outcome / extra context

Indexes:
  - (tenant_id, breach_ts)   fast daily-window queries
  - breach_type              for "all drawdown breaches" filters

Revision ID: 0019_risk_breaches
Revises: 0018_baseline_report_periods
Create Date: 2026-05-29
"""
from __future__ import annotations
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0019_risk_breaches"
down_revision: Union[str, None] = "0018_baseline_report_periods"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "risk_breaches",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "tenant_id", sa.String(), nullable=False, server_default="default"
        ),
        sa.Column(
            "breach_ts",
            sa.DateTime(),
            nullable=False,
            server_default=sa.func.current_timestamp(),
        ),
        sa.Column("breach_type", sa.String(), nullable=False),
        sa.Column("tier", sa.String(), nullable=False),
        sa.Column("limit_value", sa.Float(), nullable=True),
        sa.Column("current_value", sa.Float(), nullable=True),
        sa.Column("action_taken", sa.String(), nullable=True),
        sa.Column("strategy_id", sa.String(), nullable=True),
        sa.Column("payload_json", sa.JSON(), nullable=True),
    )
    op.create_index(
        "idx_risk_breaches_tenant_ts",
        "risk_breaches",
        ["tenant_id", "breach_ts"],
    )
    op.create_index(
        "idx_risk_breaches_type",
        "risk_breaches",
        ["breach_type"],
    )


def downgrade() -> None:
    op.drop_index("idx_risk_breaches_type", table_name="risk_breaches")
    op.drop_index("idx_risk_breaches_tenant_ts", table_name="risk_breaches")
    op.drop_table("risk_breaches")
