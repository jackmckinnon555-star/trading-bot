"""P.98 B2 — measured EXIT slippage on the trade row.

`trades.slippage_bps` (the entry leg) was NULL on every real row because
its only writer needed a `signal_price` that every fanout passes as None;
the realized cost of a round trip was observable only in `slippage_log`
(P.82, entry leg, reconciler-recovered fills only). P.98 B2 measures both
legs and persists them on the row:

  * `exit_slippage_bps` — the exit fill against its own reference
    (bracket stop leg vs the row's stop_price, target leg vs target_price,
    executor.close() vs the two-sided fresh quote mid captured before the
    close). P.82 sign convention: adverse-positive.
  * `realized_slippage_bps_round_trip` — entry + exit when BOTH are known.

Both NULLABLE and additive — existing rows stay NULL (an unknown
measurement is NULL, never 0). `cost_drag_bps` remains the submit-time
model ESTIMATE and is untouched. Fresh installs get the columns via the
bootstrap create_all+stamp path; the bootstrap schema reconciler also
self-heals them from the ORM model, so this migration is belt-and-braces
for installs that upgrade through alembic.

Revision ID: 0025_trade_exit_slippage
Revises: 0024_incidents
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0025_trade_exit_slippage"
down_revision: Union[str, None] = "0024_incidents"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_COLUMNS = ("exit_slippage_bps", "realized_slippage_bps_round_trip")


def _trade_cols() -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns("trades")}


def upgrade() -> None:
    cols = _trade_cols()
    for name in _COLUMNS:
        if name not in cols:
            op.add_column("trades", sa.Column(name, sa.Float(), nullable=True))


def downgrade() -> None:
    cols = _trade_cols()
    for name in _COLUMNS:
        if name in cols:
            op.drop_column("trades", name)
