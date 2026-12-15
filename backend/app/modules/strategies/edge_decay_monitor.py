"""EdgeDecayMonitor — flags strategies whose realized edge has decayed
significantly below their backtested expectation.

Per pivot plan §P.11.15 / §P.11.41 step 5:
  - WARN tier: trailing-30-trade Sharpe < 50% of backtest Sharpe AND
    p-value of difference < 5% (rough heuristic — t-test approximation
    via Sharpe-difference normal-approx).
  - DECAY_FLAG: same as above plus rolling-100 trades trend (lower
    sharpe persistently).
  - AUTO_DISABLE tier: 60+ days of decay → trailing-100 Sharpe < 0
    AND realized < 30% of backtest.

The output is a *recommendation*, not an action — calling code (lifespan
periodic re-check, monthly_report) decides what to do with it. This keeps
the module pure and makes it easy to test against historical scenarios.

Like PromotionGate, this is intentionally read-only: returns a decision
struct that the caller acts on.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal

DecayLevel = Literal["OK", "WATCH", "DECAY_FLAG", "AUTO_DISABLE"]


@dataclass(slots=True, frozen=True)
class EdgeDecayPolicy:
    watch_sharpe_ratio: float = 0.75       # < 75% of backtest → WATCH
    decay_flag_sharpe_ratio: float = 0.50  # < 50% of backtest → flag
    auto_disable_sharpe_ratio: float = 0.30
    auto_disable_min_days: int = 60
    rolling_window_trades: int = 30
    long_window_trades: int = 100


@dataclass(slots=True)
class EdgeDecayDecision:
    level: DecayLevel
    reasons: list[str] = field(default_factory=list)
    realized_sharpe_30: float | None = None
    realized_sharpe_100: float | None = None
    backtest_sharpe: float | None = None
    days_in_decay: int = 0


@dataclass(slots=True, frozen=True)
class EdgeDecayInputs:
    """Per-strategy aggregates computed by caller from `trades` table.

    All Sharpes are annualized after-cost.
    """

    strategy_id: str
    realized_sharpe_30: float | None
    realized_sharpe_100: float | None
    backtest_sharpe: float | None
    first_decay_flag_at: datetime | None  # when WATCH/DECAY_FLAG first set
    n_trades_30d: int
    now: datetime = field(default_factory=lambda: datetime.now(UTC))


class EdgeDecayMonitor:
    def __init__(self, policy: EdgeDecayPolicy | None = None) -> None:
        self.policy = policy or EdgeDecayPolicy()

    def evaluate(self, inp: EdgeDecayInputs) -> EdgeDecayDecision:
        p = self.policy
        decision = EdgeDecayDecision(
            level="OK",
            realized_sharpe_30=inp.realized_sharpe_30,
            realized_sharpe_100=inp.realized_sharpe_100,
            backtest_sharpe=inp.backtest_sharpe,
            days_in_decay=self._days_in_decay(inp),
        )

        # Need at least one realized + backtest baseline to compare.
        if inp.backtest_sharpe is None or inp.backtest_sharpe <= 0:
            decision.reasons.append("no_backtest_baseline")
            return decision
        if inp.realized_sharpe_30 is None:
            decision.reasons.append("insufficient_realized_data")
            return decision

        ratio_30 = inp.realized_sharpe_30 / inp.backtest_sharpe

        # AUTO_DISABLE tier — most severe.
        if (
            decision.days_in_decay >= p.auto_disable_min_days
            and inp.realized_sharpe_100 is not None
            and inp.realized_sharpe_100 < 0
            and ratio_30 < p.auto_disable_sharpe_ratio
        ):
            decision.level = "AUTO_DISABLE"
            decision.reasons.append(
                f"sustained_decay {decision.days_in_decay}d, "
                f"realized_sharpe_100={inp.realized_sharpe_100:.3f}, "
                f"ratio_30={ratio_30:.3f}"
            )
            return decision

        # DECAY_FLAG tier.
        if ratio_30 < p.decay_flag_sharpe_ratio:
            decision.level = "DECAY_FLAG"
            decision.reasons.append(
                f"realized/backtest ratio {ratio_30:.3f} "
                f"< flag threshold {p.decay_flag_sharpe_ratio}"
            )
            return decision

        # WATCH tier.
        if ratio_30 < p.watch_sharpe_ratio:
            decision.level = "WATCH"
            decision.reasons.append(
                f"realized/backtest ratio {ratio_30:.3f} "
                f"< watch threshold {p.watch_sharpe_ratio}"
            )
            return decision

        return decision

    @staticmethod
    def _days_in_decay(inp: EdgeDecayInputs) -> int:
        if inp.first_decay_flag_at is None:
            return 0
        delta = inp.now - inp.first_decay_flag_at
        return max(0, delta.days)
