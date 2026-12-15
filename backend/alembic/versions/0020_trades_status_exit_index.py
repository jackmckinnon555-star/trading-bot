"""trades (status, exit_time) composite index — P.50.B3

Serves the two hot CLOSED-by-date queries added in P.50:
  - TradesRepo.realized_pnl_today()  (P.50.B1 — equity writer + breaker)
  - TradesRepo.list_closed_on(day)   (P.50.B3 — daily report scheduler)

Both filter `WHERE status='CLOSED' AND exit_time >= ? [AND < ?]`. The
existing `idx_trades_status` alone forces a scan of all CLOSED rows;
the composite index makes the date range a direct seek.

Needed as a migration (not just models.py) because the bootstrap
schema reconciler patches missing tables/columns on existing installs,
NOT indexes — without this, installs upgraded from ≤p41.7.3 would
never gain the index.

Revision ID: 0020_trades_status_exit_index
Revises: 0019_risk_breaches
Create Date: 2026-06-09
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op


revision: str = "0020_trades_status_exit_index"
down_revision: Union[str, None] = "0019_risk_breaches"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index(
        "idx_trades_status_exit",
        "trades",
        ["status", "exit_time"],
        unique=False,
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_index("idx_trades_status_exit", table_name="trades")
