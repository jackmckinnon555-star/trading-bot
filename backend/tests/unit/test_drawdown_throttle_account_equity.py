"""P.69 — the DrawdownThrottle must measure drawdown against the REAL account
equity, not a $10k-scale `starting_equity + combined_pnl` series.

The operator's live state showed `current_dd_pct: 0.8865, peak_combined_pnl:
10584.67` on a FLAT $92.6k PAPER account — an 88.65% "drawdown" that was pure
artifact of computing DD as `$10k + combined_pnl` (the $10k baseline-book
starting_equity, polluted combined_pnl). P.56 already persists the real
`account_equity` on every equity_curve_snapshot; the fix is to prefer it.
"""
from __future__ import annotations

from types import SimpleNamespace

from app.modules.risk.drawdown_throttle import compute_drawdown_equity


def _rows(account_equities=None, combined_pnls=None):
    """Build snapshot-like rows. Either series may be provided."""
    n = len(account_equities or combined_pnls or [])
    out = []
    for i in range(n):
        kw = {}
        if account_equities is not None:
            kw["account_equity"] = account_equities[i]
        if combined_pnls is not None:
            kw["combined_pnl"] = combined_pnls[i]
        out.append(SimpleNamespace(**kw))
    return out


def test_flat_real_account_is_near_zero_drawdown():
    """A flat ~$92.6k account (the operator's actual state) → ~0% DD, NOT the
    88.65% the old combined_pnl/$10k math produced."""
    rows = _rows(account_equities=[92620.22] * 11 + [92384.75])
    dd, peak, cur = compute_drawdown_equity(rows, starting_equity=100_000.0)
    assert peak == 92620.22
    assert cur == 92384.75
    assert dd < 0.01  # ~0.25% — a real, tiny drawdown


def test_real_account_drawdown_from_peak_is_correct():
    """An account that ran to a peak then gave back is measured correctly."""
    rows = _rows(account_equities=[100_000, 105_000, 102_000, 94_500])
    dd, peak, cur = compute_drawdown_equity(rows, starting_equity=100_000.0)
    assert peak == 105_000 and cur == 94_500
    assert dd == (105_000 - 94_500) / 105_000  # 10%


def test_account_equity_preferred_over_combined_pnl():
    """When both columns exist, the real account value wins (the combined_pnl
    path would give a wildly different, $10k-scale answer)."""
    rows = _rows(
        account_equities=[92_600.0, 92_600.0],
        combined_pnls=[500.0, -8_000.0],  # the polluted series the bug used
    )
    dd, peak, cur = compute_drawdown_equity(rows, starting_equity=10_000.0)
    assert peak == 92_600.0 and cur == 92_600.0
    assert dd == 0.0  # flat real account; the combined_pnl path is ignored


def test_legacy_rows_without_account_equity_use_combined_pnl_path():
    """Backward compatibility: rows that predate the account_equity column (or
    the unit tests' SimpleNamespace rows) still use the combined_pnl math."""
    rows = _rows(combined_pnls=[0.0, 500.0, -200.0])
    dd, peak, cur = compute_drawdown_equity(rows, starting_equity=10_000.0)
    # account_value = 10_000 + pnl: peak 10_500, current 9_800 → DD ~6.67%
    assert peak == 10_500.0 and cur == 9_800.0
    assert abs(dd - (700.0 / 10_500.0)) < 1e-9
