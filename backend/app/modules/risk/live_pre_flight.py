"""live_pre_flight — orchestrator that runs every safety check in fail-fast order.

Order is critical:
  1. live trading lock      (cheapest — env+CLI+files)
  2. daily-loss breaker     (already-fired check; one bool)
  3. intraday margin
  4. wash sale (informational — does NOT block; flagged for tax-lot adjustment)
  5. live ceilings          (5 hard caps)
  6. equity sanity          (pulls account from broker — most expensive, last)
  7. bracket sanity         (stop ≥ $0.01 from entry)
  8. position size sanity   (qty * entry ≤ ceilings.max_position_value(equity))

All-pass fast-path overhead target: < 1 ms (per plan Step 50 acceptance).
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import structlog

from app.modules.executor.live_trading_lock import LiveTradingLock
from app.modules.risk.daily_loss_breaker import BreakerTier
from app.modules.risk.intraday_margin_monitor import IntradayMarginMonitor, MarginCheck
from app.modules.risk.live_ceilings import (
    CeilingCheckResult,
    LiveCeilingConfig,
    check_live_ceilings,
)

log = structlog.get_logger("risk.pre_flight")


@dataclass(slots=True)
class PreFlightInputs:
    proposed_position_value: float
    proposed_qty: int
    proposed_dollar_risk: float
    proposed_entry_price: float
    proposed_stop_price: float

    equity: float
    sum_open_market_value: float
    current_open_positions: int
    cumulative_dollar_risk_today: float
    trades_today: int


@dataclass(slots=True)
class PreFlightReport:
    passed: bool
    failed: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


async def live_pre_flight(
    *,
    inputs: PreFlightInputs,
    live_lock: LiveTradingLock,
    breaker_tier: BreakerTier,
    intraday: IntradayMarginMonitor,
    ceilings: LiveCeilingConfig,
    wash_sale_check: Callable[[], Awaitable[list[str]]] | None = None,
    broker_legacy_pdt: bool = False,
) -> PreFlightReport:
    failed: list[str] = []
    notes: list[str] = []

    # 1. Live lock
    lock = await live_lock.is_unlocked()
    if not lock.unlocked:
        failed.extend(f"lock:{r}" for r in lock.failed)
        return PreFlightReport(passed=False, failed=failed, notes=notes)

    # 2. Daily loss breaker
    if breaker_tier >= BreakerTier.PAUSE:
        failed.append(f"breaker:{breaker_tier.name}")
        return PreFlightReport(passed=False, failed=failed, notes=notes)

    # 3. Intraday margin
    margin: MarginCheck = intraday.check(
        equity=inputs.equity,
        sum_open_market_value=inputs.sum_open_market_value,
        new_position_value=inputs.proposed_position_value,
        broker_legacy_pdt_enforced=broker_legacy_pdt,
    )
    if not margin.allowed:
        failed.append(f"margin:{margin.reason}")
        return PreFlightReport(passed=False, failed=failed, notes=notes)

    # 4. Wash sale (informational)
    if wash_sale_check is not None:
        try:
            wash = await wash_sale_check()
            if wash:
                notes.extend(f"wash_sale:{w}" for w in wash)
        except Exception as e:
            notes.append(f"wash_sale_check_err:{e}")

    # 5. Live ceilings (P.91 — equity-relative; the dollar caps derive from
    # the account equity, min'd with any absolute cap the operator pinned)
    ceil: CeilingCheckResult = check_live_ceilings(
        config=ceilings,
        equity=inputs.equity,
        proposed_position_value=inputs.proposed_position_value,
        proposed_qty=inputs.proposed_qty,
        current_open_positions=inputs.current_open_positions,
        cumulative_dollar_risk_today=inputs.cumulative_dollar_risk_today,
        proposed_dollar_risk=inputs.proposed_dollar_risk,
        trades_today=inputs.trades_today,
    )
    if not ceil.allowed:
        failed.extend(f"ceiling:{c}" for c in ceil.failed)
        return PreFlightReport(passed=False, failed=failed, notes=notes)

    # 6. Equity sanity (coarse — bigger broker checks live in get_account)
    if inputs.equity <= 0:
        failed.append("equity:zero_or_negative")
        return PreFlightReport(passed=False, failed=failed, notes=notes)

    # 7. Bracket sanity
    bracket_distance = abs(inputs.proposed_entry_price - inputs.proposed_stop_price)
    if bracket_distance < 0.01:
        failed.append(f"bracket:stop_too_close(${bracket_distance:.4f})")
        return PreFlightReport(passed=False, failed=failed, notes=notes)

    # 8. Position size sanity (paranoia: redundant with ceilings #1)
    if inputs.proposed_position_value > ceilings.max_position_value(inputs.equity):
        failed.append("size:exceeds_max_position_value")
        return PreFlightReport(passed=False, failed=failed, notes=notes)

    # All-pass.
    return PreFlightReport(passed=True, failed=[], notes=notes)
