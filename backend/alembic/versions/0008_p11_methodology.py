"""P.11 methodology — cost-honest schema columns

Per pivot plan §P.11.32, every trade now records the cost-vs-edge
estimate at decision time so post-hoc analysis can decompose realized
P&L into alpha vs friction vs cost-model error. Per-strategy snapshots
gain realized-vs-backtest deviation columns so PromotionGate +
EdgeDecayMonitor have the data they need.

Schema additions (all nullable — back-compat with pre-P.11 trades):

  trades.expected_edge_dollars            FLOAT
  trades.expected_costs_dollars           FLOAT
  trades.cost_drag_bps                    FLOAT
  trades.vol_target_mult                  FLOAT
  trades.regime_at_entry                  TEXT

  strategy_track_record.realized_slippage_bps_p50         FLOAT
  strategy_track_record.realized_slippage_bps_p95         FLOAT
  strategy_track_record.cost_drag_bps_avg                 FLOAT
  strategy_track_record.expected_vs_realized_sharpe_ratio FLOAT
  strategy_track_record.backtest_sharpe                   FLOAT

  engine_state new keys (no schema change — JSON store):
    - mode                              ("DEMO" | "PAPER" | "LIVE")
    - paper_start_date_per_strategy     {strategy_id: ISO date}

Revision ID: 0008_p11_methodology
Revises: 0007_strategy_track_record
Create Date: 2026-04-27
"""
from __future__ import annotations
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0008_p11_methodology"
down_revision: Union[str, None] = "0007_strategy_track_record"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Columns are nullable so existing rows back-fill cleanly with NULLs.
TRADE_COLS = (
    ("expected_edge_dollars", sa.Float()),
    ("expected_costs_dollars", sa.Float()),
    ("cost_drag_bps", sa.Float()),
    ("vol_target_mult", sa.Float()),
    ("regime_at_entry", sa.String()),
)

TRACK_COLS = (
    ("realized_slippage_bps_p50", sa.Float()),
    ("realized_slippage_bps_p95", sa.Float()),
    ("cost_drag_bps_avg", sa.Float()),
    ("expected_vs_realized_sharpe_ratio", sa.Float()),
    ("backtest_sharpe", sa.Float()),
)


def upgrade() -> None:
    # SQLite's ALTER TABLE is happy adding nullable columns one at a time.
    # batch_alter_table also works on Postgres without rewriting the table.
    with op.batch_alter_table("trades") as batch:
        for name, col_type in TRADE_COLS:
            batch.add_column(sa.Column(name, col_type, nullable=True))

    with op.batch_alter_table("strategy_track_record") as batch:
        for name, col_type in TRACK_COLS:
            batch.add_column(sa.Column(name, col_type, nullable=True))

    op.create_index(
        "idx_trades_regime_at_entry",
        "trades",
        ["regime_at_entry"],
    )


def downgrade() -> None:
    op.drop_index("idx_trades_regime_at_entry", table_name="trades")

    with op.batch_alter_table("strategy_track_record") as batch:
        for name, _ in TRACK_COLS:
            batch.drop_column(name)

    with op.batch_alter_table("trades") as batch:
        for name, _ in TRADE_COLS:
            batch.drop_column(name)
