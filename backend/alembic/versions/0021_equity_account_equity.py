"""equity_curve_snapshots.account_equity — P.56

Adds the absolute broker account equity column that drives the
dashboard's account-total P&L + the real equity curve. The equity
writer records `alpaca.get_account().equity` every cycle (both
AlpacaClient and DemoBroker implement get_account()).

Needed as a migration (not only models.py) for the clean
migrate-from-head path; the bootstrap schema reconciler ALSO adds the
column additively on existing installs (it diffs model↔DB columns),
so operators upgrading from ≤p41.8.0 gain it on next boot regardless.

Revision ID: 0021_equity_account_equity
Revises: 0020_trades_status_exit_index
Create Date: 2026-06-16
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0021_equity_account_equity"
down_revision: Union[str, None] = "0020_trades_status_exit_index"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column(table: str, column: str) -> bool:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    return any(c["name"] == column for c in insp.get_columns(table))


def upgrade() -> None:
    # Idempotent: the bootstrap reconciler may have already added it.
    if not _has_column("equity_curve_snapshots", "account_equity"):
        op.add_column(
            "equity_curve_snapshots",
            sa.Column("account_equity", sa.Float(), nullable=True),
        )


def downgrade() -> None:
    with op.batch_alter_table("equity_curve_snapshots") as batch:
        batch.drop_column("account_equity")
