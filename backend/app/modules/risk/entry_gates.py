"""10-gate entry validator — 3 gates ENFORCE here, 6 defer, 1 is a real gap.

Written as a 10-gate design, wired into the orchestrator by P.90 B10. An
honest reading of what it actually does at proposal time (PAPER/LIVE; DEMO
is exempt so the heartbeat's 8s cadence isn't strangled by the 5-min
cooldown):

ENFORCING (this module is the only thing that checks them):
  3. Per-symbol cooldown — 5 min between entry attempts. The churn /
     rate-limit protection nothing else provides.
  4. Concurrency cap — defense-in-depth AHEAD of the submit-time
     PAPER/LIVE ceilings, so a proposal over the cap is rejected with an
     audited reason instead of burning a sizing pass.
  8. Bracket sanity — stop >= $0.01 from entry.

NEUTRALISED, with a tighter enforcer downstream (the orchestrator passes a
pass-through value rather than faking data it cannot honestly source):
  1. Score           -> each strategy's own `min_score` gate.
  2. Existing OPEN   -> the `symbol_already_open` guard in
                        `_handle_proposal`, which runs BEFORE this one.
  5. Sector cap      -> SmartSizer's returns-based correlation kill. No
                        sector map exists, and a measured return
                        correlation subsumes a static sector label (the
                        real cluster is the high-beta risk-on block, which
                        a "mega-cap"-style label misses).
  6. Correlation cap -> SmartSizer's correlation kill, which prices the
                        candidate against the live book.
  7. Daily loss cap  -> DailyLossBreaker (5 tiers, not one threshold).
  9. Quote spread    -> per-strategy spread gates + the P.70.B
                        execution-time skip. The flat 8bps cap here would
                        BREAK strategies with legitimately wider
                        thresholds (SMALL_CAP_RUNNER runs at 25bps).

THE ONE REAL GAP:
 10. Earnings window — no earnings calendar is threaded to the
     orchestrator, and nothing else refuses an entry inside +/-24h of an
     earnings print. Genuinely uncovered; a standing follow-up.

`evaluate_entry_gates` itself still checks all ten — the neutralisation is
in what the CALLER passes, so a future caller with real sector/earnings
data gets the full validator for free. Returns (False, reason_list) on
rejection; the first failing gate is the primary `reason`, but ALL failing
gates are returned so dashboards can surface the full reject reason set.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

from app.modules.risk.config import (
    COOLDOWN_SECONDS,
    CORRELATION_CAP,
    DAILY_LOSS_PCT,
    EARNINGS_WINDOW_HOURS,
    MAX_CONCURRENT_POSITIONS,
    MAX_PER_SECTOR,
    MAX_SPREAD_BPS,
)


@dataclass(slots=True)
class EntryGateInputs:
    symbol: str
    sector: str
    score: float
    min_score_required: float

    has_existing_open: bool
    seconds_since_last_attempt: float

    open_position_count: int
    sector_open_position_count: int
    max_correlation_with_book: float

    starting_equity: float
    realized_pnl_today: float
    unrealized_pnl_today: float

    bracket_distance_dollars: float
    quote_spread_bps: float | None

    earnings_within_window_h: float | None  # hours to earnings — None = no event known


@dataclass(slots=True)
class EntryGateResult:
    passed: bool
    failed: list[str] = field(default_factory=list)
    primary_reason: str | None = None


def evaluate_entry_gates(inp: EntryGateInputs) -> EntryGateResult:
    failed: list[str] = []

    # 1. Score threshold
    if inp.score < inp.min_score_required:
        failed.append(f"score_below_min({inp.score:.2f}<{inp.min_score_required:.2f})")

    # 2. No existing open
    if inp.has_existing_open:
        failed.append("existing_open_position")

    # 3. Cooldown
    if inp.seconds_since_last_attempt < COOLDOWN_SECONDS:
        failed.append(f"cooldown({inp.seconds_since_last_attempt:.0f}s<{COOLDOWN_SECONDS}s)")

    # 4. Concurrency cap
    if inp.open_position_count >= MAX_CONCURRENT_POSITIONS:
        failed.append(f"concurrency_cap({inp.open_position_count}>={MAX_CONCURRENT_POSITIONS})")

    # 5. Sector cap
    if inp.sector_open_position_count >= MAX_PER_SECTOR:
        failed.append(f"sector_cap_{inp.sector}({inp.sector_open_position_count}>={MAX_PER_SECTOR})")

    # 6. Correlation cap
    if inp.max_correlation_with_book > CORRELATION_CAP:
        failed.append(
            f"correlation_cap({inp.max_correlation_with_book:.2f}>{CORRELATION_CAP:.2f})"
        )

    # 7. Daily loss cap
    if inp.starting_equity > 0:
        loss_frac = -(inp.realized_pnl_today + inp.unrealized_pnl_today) / inp.starting_equity
        if loss_frac >= DAILY_LOSS_PCT:
            failed.append(f"daily_loss_cap({loss_frac:.2%}>={DAILY_LOSS_PCT:.0%})")

    # 8. Bracket sanity
    if inp.bracket_distance_dollars < 0.01:
        failed.append(f"stop_too_close(${inp.bracket_distance_dollars:.4f})")

    # 9. Spread cap
    if inp.quote_spread_bps is not None and inp.quote_spread_bps > MAX_SPREAD_BPS:
        failed.append(f"spread_wide({inp.quote_spread_bps:.1f}bps>{MAX_SPREAD_BPS:.0f}bps)")

    # 10. Earnings window
    if (
        inp.earnings_within_window_h is not None
        and abs(inp.earnings_within_window_h) <= EARNINGS_WINDOW_HOURS
    ):
        failed.append(
            f"earnings_window({inp.earnings_within_window_h:.1f}h<={EARNINGS_WINDOW_HOURS}h)"
        )

    return EntryGateResult(
        passed=not failed,
        failed=failed,
        primary_reason=failed[0] if failed else None,
    )


def is_within_earnings_window(
    *, earnings_at: datetime | None, now: datetime | None = None,
    window_hours: int = EARNINGS_WINDOW_HOURS,
) -> bool:
    if earnings_at is None:
        return False
    n = now or datetime.now(UTC)
    delta = abs((earnings_at - n).total_seconds()) / 3600.0
    return delta <= window_hours


def starting_equity_floor(equity: float, daily_loss_pct: float = DAILY_LOSS_PCT) -> float:
    """The equity level at which the daily loss cap fires."""
    return equity * (1.0 - daily_loss_pct)


def correlation_proxy(returns_a: list[float], returns_b: list[float]) -> float:
    """Pearson correlation of two equal-length return series, clipped to [-1,1]."""
    n = min(len(returns_a), len(returns_b))
    if n < 5:
        return 0.0
    a = returns_a[-n:]
    b = returns_b[-n:]
    ma = sum(a) / n
    mb = sum(b) / n
    cov = sum((a[i] - ma) * (b[i] - mb) for i in range(n)) / max(1, n - 1)
    var_a = sum((x - ma) ** 2 for x in a) / max(1, n - 1)
    var_b = sum((x - mb) ** 2 for x in b) / max(1, n - 1)
    if var_a <= 0 or var_b <= 0:
        return 0.0
    rho = cov / ((var_a ** 0.5) * (var_b ** 0.5))
    return max(-1.0, min(1.0, rho))
