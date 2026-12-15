"""agent_sessions — P.41.A.2 persistent tool-use loop sessions.

Each row captures one agent run: original request, mode, status,
token + tool-call counters, files modified, outcome summary,
streamed events. Replaces P.40's `support_agent_history` ring
buffer (which stays for backwards compat but is no longer the
primary record).

Revision ID: 0015_agent_sessions
Revises: 0014_freeze_windows
Create Date: 2026-05-04
"""
from __future__ import annotations
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0015_agent_sessions"
down_revision: Union[str, None] = "0014_freeze_windows"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "agent_sessions",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("started_at", sa.DateTime(), nullable=False,
                  server_default=sa.func.current_timestamp()),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("status", sa.String(), nullable=False, server_default="active"),
        sa.Column("trigger_source", sa.String(), nullable=False,
                  server_default="operator_drawer"),
        sa.Column("trigger_payload_json", sa.Text(), nullable=True),
        sa.Column("request_text", sa.Text(), nullable=False),
        sa.Column("mode_at_start", sa.String(), nullable=False, server_default="DEMO"),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("tokens_in", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("tokens_out", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cost_usd", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("tool_calls_made", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("elapsed_s", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("files_modified_json", sa.Text(), nullable=True),
        sa.Column("events_json", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "status IN ('active','fixed','could_not_fix','needs_operator',"
            "'aborted','token_budget_exceeded','time_budget_exceeded',"
            "'tool_call_budget_exceeded','no_finish_called')",
            name="ck_agent_sessions_status",
        ),
    )
    op.create_index(
        "idx_agent_sessions_started_desc",
        "agent_sessions",
        ["started_at"],
    )
    op.create_index(
        "idx_agent_sessions_status",
        "agent_sessions",
        ["status"],
    )


def downgrade() -> None:
    op.drop_index("idx_agent_sessions_status", table_name="agent_sessions")
    op.drop_index("idx_agent_sessions_started_desc", table_name="agent_sessions")
    op.drop_table("agent_sessions")
