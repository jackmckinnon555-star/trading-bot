"""P.91 Batch 5 review — tag equity snapshots with the MODE they measured.

The account baseline became mode-keyed in Batch 5, but
`equity_curve_snapshots` was not. One SQLite file serves DEMO, PAPER and
LIVE, so after a runtime PAPER -> LIVE switch the P/L header's last-known
fallback and the account equity curve would take the newest snapshot — a
PAPER-account equity — and subtract the LIVE baseline from it. On the
operator's real numbers that flips a genuinely ~$0 reading into a large
fabricated PROFIT: the single most misleading thing the headline can do.

Additive + nullable. Existing rows keep `mode = NULL`, which readers treat
as "mode unknown, do not attribute" rather than guessing.

Revision ID: 0023_equity_snapshot_mode
Revises: 0022_conviction_snapshots
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0023_equity_snapshot_mode"
down_revision: Union[str, None] = "0022_conviction_snapshots"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    cols = {
        c["name"]
        for c in sa.inspect(op.get_bind()).get_columns("equity_curve_snapshots")
    }
    if "mode" not in cols:
        op.add_column(
            "equity_curve_snapshots",
            sa.Column("mode", sa.String(length=8), nullable=True),
        )


def downgrade() -> None:
    cols = {
        c["name"]
        for c in sa.inspect(op.get_bind()).get_columns("equity_curve_snapshots")
    }
    if "mode" in cols:
        op.drop_column("equity_curve_snapshots", "mode")
