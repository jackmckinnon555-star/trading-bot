"""P.41.I — extend baseline_reports with period_kind + period_label.

Adds two columns so the same table can hold WEEKLY / MONTHLY / ANNUAL
report rows. The existing UNIQUE(tenant_id, iso_week) constraint is
replaced by UNIQUE(tenant_id, period_kind, period_label). Existing rows
backfill as period_kind='WEEKLY', period_label = iso_week so the report
ID set is preserved.

Uses batch_alter_table for SQLite (in-place ALTER on UNIQUE is not
supported without a table rebuild).
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0018_baseline_report_periods"
down_revision: Union[str, None] = "0017_baseline"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("baseline_reports") as batch:
        batch.add_column(
            sa.Column(
                "period_kind",
                sa.String(),
                nullable=False,
                server_default="WEEKLY",
            ),
        )
        batch.add_column(
            sa.Column(
                "period_label",
                sa.String(),
                nullable=False,
                server_default="",
            ),
        )
    # Backfill period_label = iso_week for existing rows (period_kind
    # already defaulted to WEEKLY by server_default).
    op.execute(
        "UPDATE baseline_reports SET period_label = iso_week "
        "WHERE period_label = '' OR period_label IS NULL",
    )
    # Recreate the unique constraint to span period_kind + period_label.
    with op.batch_alter_table("baseline_reports") as batch:
        batch.drop_constraint(
            "uq_baseline_reports_tenant_week", type_="unique",
        )
        batch.create_unique_constraint(
            "uq_baseline_reports_tenant_period",
            ["tenant_id", "period_kind", "period_label"],
        )
    op.create_index(
        "idx_baseline_reports_period",
        "baseline_reports",
        ["period_kind", "period_label"],
    )


def downgrade() -> None:
    op.drop_index(
        "idx_baseline_reports_period", table_name="baseline_reports",
    )
    with op.batch_alter_table("baseline_reports") as batch:
        batch.drop_constraint(
            "uq_baseline_reports_tenant_period", type_="unique",
        )
        batch.create_unique_constraint(
            "uq_baseline_reports_tenant_week",
            ["tenant_id", "iso_week"],
        )
        batch.drop_column("period_label")
        batch.drop_column("period_kind")
