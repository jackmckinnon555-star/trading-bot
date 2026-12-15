"""agent_inbox — P.41.A.3 auto-captured 5xx/404 → agent fix candidates.

The error_capture middleware writes one row per failing /api/* response.
Operator (or P.41.B auto-spawn) consumes a row by clicking "🤖 Fix this"
in the Support drawer's Inbox panel; the resulting agent_session row's
id stamps `consumed_by_session_id` + `consumed_outcome`.

Revision ID: 0016_agent_inbox
Revises: 0015_agent_sessions
Create Date: 2026-05-04
"""
from __future__ import annotations
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0016_agent_inbox"
down_revision: Union[str, None] = "0015_agent_sessions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "agent_inbox",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("ts", sa.DateTime(), nullable=False,
                  server_default=sa.func.current_timestamp()),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("path", sa.String(), nullable=True),
        sa.Column("status_code", sa.Integer(), nullable=True),
        sa.Column("payload_json", sa.Text(), nullable=True),
        sa.Column("consumed_at", sa.DateTime(), nullable=True),
        sa.Column("consumed_by_session_id", sa.Integer(), nullable=True),
        sa.Column("consumed_outcome", sa.String(), nullable=True),
        sa.CheckConstraint(
            "source IN ('5xx','4xx','frontend_error','dead_loop',"
            "'audit_corruption','operator_explicit')",
            name="ck_agent_inbox_source",
        ),
        sa.CheckConstraint(
            "consumed_outcome IS NULL OR consumed_outcome IN "
            "('fixed','could_not_fix','ignored','dismissed')",
            name="ck_agent_inbox_outcome",
        ),
    )
    op.create_index(
        "idx_agent_inbox_unconsumed",
        "agent_inbox",
        ["consumed_at", "ts"],
    )
    op.create_index(
        "idx_agent_inbox_path_ts",
        "agent_inbox",
        ["path", "ts"],
    )


def downgrade() -> None:
    op.drop_index("idx_agent_inbox_path_ts", table_name="agent_inbox")
    op.drop_index("idx_agent_inbox_unconsumed", table_name="agent_inbox")
    op.drop_table("agent_inbox")
