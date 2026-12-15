"""Combinatorial Purged Cross-Validation (López de Prado, "Advances in
Financial Machine Learning", 2018).

CPCV avoids the lookahead bias of vanilla walk-forward by:
  1. Splitting time into N groups.
  2. For each combination of `k` groups used as test set (C(N, k) splits),
     train on the remaining N-k groups.
  3. PURGE training samples whose label-window overlaps with any test sample
     (label_window_days = 1 day for intraday; the embargo also extends).
  4. Apply a forward EMBARGO of `embargo_days` after each test fold so
     leakage from autocorrelated returns is excluded.

Output: list of (train_indices, test_indices) — caller iterates.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import combinations

from app.modules.optimizer.walk_forward import TradeRow


@dataclass(slots=True)
class CpcvSplit:
    train: list[TradeRow]
    test: list[TradeRow]


def _date_groups(rows: list[TradeRow], n_groups: int) -> list[list[int]]:
    """Partition row indices into `n_groups` contiguous-by-date buckets."""
    if not rows:
        return []
    sorted_idx = sorted(range(len(rows)), key=lambda i: rows[i].ts)
    span = max(1, len(sorted_idx) // n_groups)
    groups: list[list[int]] = []
    for g in range(n_groups):
        start = g * span
        end = (g + 1) * span if g < n_groups - 1 else len(sorted_idx)
        groups.append(sorted_idx[start:end])
    return groups


def cpcv_splits(
    rows: list[TradeRow],
    *,
    n_groups: int = 6,
    k_test_groups: int = 2,
    embargo_days: int = 1,
    label_window_days: int = 1,
) -> list[CpcvSplit]:
    if not rows:
        return []
    if k_test_groups >= n_groups:
        raise ValueError("k_test_groups must be < n_groups")
    groups = _date_groups(rows, n_groups)

    splits: list[CpcvSplit] = []
    embargo = timedelta(days=embargo_days)
    label = timedelta(days=label_window_days)

    for combo in combinations(range(n_groups), k_test_groups):
        test_idx_set: set[int] = set()
        for gi in combo:
            test_idx_set.update(groups[gi])
        test_rows = [rows[i] for i in test_idx_set]
        if not test_rows:
            continue
        # Determine purged windows from test rows.
        test_intervals: list[tuple[datetime, datetime]] = []
        for r in test_rows:
            test_intervals.append((r.ts - label, r.ts + label + embargo))

        train_rows: list[TradeRow] = []
        for i, r in enumerate(rows):
            if i in test_idx_set:
                continue
            purged = False
            for s, e in test_intervals:
                if s <= r.ts <= e:
                    purged = True
                    break
            if not purged:
                train_rows.append(r)

        splits.append(CpcvSplit(train=train_rows, test=test_rows))

    return splits


def per_fold_test_pnls(splits: Iterable[CpcvSplit]) -> list[list[float]]:
    return [[t.pnl for t in s.test] for s in splits]
