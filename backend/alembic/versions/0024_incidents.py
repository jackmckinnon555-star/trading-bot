"""P.92 Part B — the `incidents` table: the app's persistent memory of its
own operational failures.

Every critical audit action upserts a row keyed by fingerprint (action +
stable payload keys), so recurrence accumulates as count/first_seen/
last_seen instead of every boot starting amnesiac. Fresh installs get the
table via the bootstrap create_all+stamp path; this migration covers
existing installs (the bootstrap schema reconciler self-heals COLUMNS, not
tables, so a real migration is required for a new table).

Revision ID: 0024_incidents
Revises: 0023_equity_snapshot_mode
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0024_incidents"
down_revision: Union[str, None] = "0023_equity_snapshot_mode"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    insp = sa.inspect(op.get_bind())
    if "incidents" in insp.get_table_names():
        return
    op.create_table(
        "incidents",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column(
            "tenant_id", sa.String, nullable=False, server_default="default"
        ),
        sa.Column("fingerprint", sa.String, nullable=False),
        sa.Column("action", sa.String, nullable=False),
        sa.Column(
            "severity", sa.String, nullable=False, server_default="CRITICAL"
        ),
        sa.Column("first_seen", sa.DateTime, nullable=False),
        sa.Column("last_seen", sa.DateTime, nullable=False),
        sa.Column("count", sa.Integer, nullable=False, server_default="1"),
        sa.Column("status", sa.String, nullable=False, server_default="OPEN"),
        sa.Column("last_payload_json", sa.JSON, nullable=True),
        sa.Column("resolution_note", sa.String, nullable=True),
        sa.Column("resolved_at", sa.DateTime, nullable=True),
        sa.Column("resolved_by", sa.String, nullable=True),
        sa.UniqueConstraint("tenant_id", "fingerprint", name="uq_incident_fp"),
    )
    op.create_index(
        "idx_incidents_status",
        "incidents",
        ["tenant_id", "status", "last_seen"],
    )


def downgrade() -> None:
    insp = sa.inspect(op.get_bind())
    if "incidents" in insp.get_table_names():
        op.drop_index("idx_incidents_status", table_name="incidents")
        op.drop_table("incidents")
