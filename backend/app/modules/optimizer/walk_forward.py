"""Walk-forward fold construction.

Per plan Step 26:
  - 5 folds (default)
  - train window = 60 days
  - test window  = 14 days
  - embargo      = 1 day  (purge boundary)
  - drop folds with < 30 train trades or < 5 test trades
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta


@dataclass(slots=True)
class TradeRow:
    ts: datetime
    symbol: str
    side: str
    entry_price: float
    exit_price: float
    pnl: float


@dataclass(slots=True)
class Fold:
    train: list[TradeRow]
    test: list[TradeRow]
    train_start: datetime
    train_end: datetime
    test_start: datetime
    test_end: datetime


def build_walk_forward_folds(
    history: list[TradeRow],
    *,
    n: int = 5,
    train_days: int = 60,
    test_days: int = 14,
    embargo_days: int = 1,
    min_train_trades: int = 30,
    min_test_trades: int = 5,
) -> list[Fold]:
    if not history:
        return []
    history_sorted = sorted(history, key=lambda t: t.ts)
    earliest = history_sorted[0].ts
    latest = history_sorted[-1].ts

    span = (latest - earliest).total_seconds() / 86_400
    cycle_len = train_days + embargo_days + test_days
    if span < cycle_len:
        return []

    # Step folds across history with stride = test_days so they don't overlap.
    folds: list[Fold] = []
    cur_train_start = earliest
    while True:
        cur_train_end = cur_train_start + timedelta(days=train_days)
        embargo_end = cur_train_end + timedelta(days=embargo_days)
        cur_test_end = embargo_end + timedelta(days=test_days)
        if cur_test_end > latest:
            break

        train_rows = [
            t for t in history_sorted if cur_train_start <= t.ts < cur_train_end
        ]
        test_rows = [
            t for t in history_sorted if embargo_end <= t.ts < cur_test_end
        ]

        if (
            len(train_rows) >= min_train_trades
            and len(test_rows) >= min_test_trades
        ):
            folds.append(
                Fold(
                    train=train_rows,
                    test=test_rows,
                    train_start=cur_train_start,
                    train_end=cur_train_end,
                    test_start=embargo_end,
                    test_end=cur_test_end,
                )
            )

        cur_train_start = cur_train_start + timedelta(days=test_days)
        if len(folds) >= n:
            break
    return folds
