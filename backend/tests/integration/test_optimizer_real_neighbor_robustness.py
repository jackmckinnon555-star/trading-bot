"""P.A.3 acceptance — neighbor robustness is computed against real fold
replays, NOT the previous `best_result.fitness * 0.95` placeholder.

Test strategy:
  - Build a synthetic but DIFFERENTIATED PnL distribution where one combo
    is genuinely better than its neighbors. The placeholder version of
    runner.py would always report `robustness ≈ 0.95` regardless of input.
  - The fix should produce a robustness value that depends on the actual
    fitness ratios across neighbors.
"""
from __future__ import annotations
import pytest

from app.modules.optimizer.evaluator import (
    evaluate,
    replay_trade_pnls,
)
from app.modules.optimizer.grid import AtrCombo


def test_neighbor_robustness_responds_to_distribution():
    """Neighbors with materially worse fitness produce robustness < 1.0."""
    from app.modules.optimizer.dsr import neighbor_robustness

    best_fit = 1.00
    # All neighbors at 95% of best → robustness 1.0 by definition (>= floor).
    all_at_95 = [0.95] * 8
    assert neighbor_robustness(best_fit, all_at_95, floor_pct=0.90) == 1.0

    # Half of neighbors below 0.90 floor → robustness 0.5.
    half_low = [0.95, 0.95, 0.95, 0.95, 0.50, 0.50, 0.50, 0.50]
    assert neighbor_robustness(best_fit, half_low, floor_pct=0.90) == 0.5

    # All neighbors below floor → robustness 0.
    all_low = [0.50] * 8
    assert neighbor_robustness(best_fit, all_low, floor_pct=0.90) == 0.0


def test_neighbor_replay_uses_real_fold_data():
    """Replaying neighbors against the same fold data yields per-neighbor
    fitness that DIFFERS from `best * 0.95`. (Placeholder bug regression.)"""
    # Two combos with very different R:R should produce different fitness
    # under the same input pnls.
    base = AtrCombo(atr_stop_mult=2.0, atr_target_mult=4.0, hold_mult=2.0)
    aggressive = AtrCombo(atr_stop_mult=1.0, atr_target_mult=6.0, hold_mult=2.0)

    # Realistic mix: 60% wins of +1.0, 40% losses of -1.0.
    pnls = [+1.0] * 60 + [-1.0] * 40

    base_replayed = replay_trade_pnls(aggressive, pnls, prior_combo=base)
    base_fit = evaluate(aggressive, base_replayed)
    base_self = evaluate(base, replay_trade_pnls(base, pnls, prior_combo=base))

    # Aggressive scales wins up by 6/4=1.5 and losses down by 1/2=0.5,
    # so its replayed PnL should be substantially different from base.
    assert base_fit.fitness != pytest.approx(base_self.fitness * 0.95, abs=1e-6), (
        f"placeholder regression: aggressive.fitness={base_fit.fitness:.4f} "
        f"is exactly 0.95×base.fitness={base_self.fitness:.4f}"
    )
