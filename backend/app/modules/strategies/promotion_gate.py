"""PromotionGate — refuses to promote a strategy to enabled state until
its paper-traded performance is within tolerance of its backtest claim.

Per pivot plan §P.11.7 / §P.11.41 step 4:
  - ≥ N days of paper trading (default 30)
  - ≥ N paper trades (default 30)
  - realized_sharpe ≥ ratio × backtest_sharpe (default 0.5)
  - realized_slippage ≤ ratio × backtest_slippage_estimate (default 1.25)
  - no breaker fires in evaluation window

If any criterion fails, the strategy registers in DISABLED state with a
human-readable list of unmet criteria. The operator must explicitly
re-enable via UI/API after addressing the issue — never bypassed in
software.

This module is intentionally read-only: it does not mutate strategy
state, it just answers "should this strategy be allowed to trade right
now?". Callers (lifespan.py registration, periodic re-check) decide
what to do with the answer.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any


# ───────────────────── P.100 P0.6 — reason codes ─────────────────────
#
# `EnableStrategyConfirm.tsx` used to derive its copy key and its pass/fail
# tick by splitting each reason on "(" — but every DETAILED reason this
# module emits puts its detail after ": ". Each of those missed its lookup,
# and a missed lookup rendered as a GREEN TICK: a strategy failing days,
# trades, the realized-Sharpe ratio, slippage and the breaker criteria
# showed a full checklist of ticks beside the "NOT MET" banner. On the one
# screen where the operator commits real capital.
#
# The fix is to stop parsing reasons in the browser. The gate now publishes
# the stable code for every reason it can emit, the seven criteria those
# codes belong to, and — per criterion — pass / fail / not_evaluated.


def reason_code(reason: str) -> str:
    """The stable code of a reason string: everything before the first ':'.

    Details are formatted after ": " (never in parentheses) — that mismatch
    is the root of the bug this replaces."""
    return (reason or "").split(":", 1)[0].strip()


@dataclass(slots=True, frozen=True)
class Criterion:
    """One of the seven things the gate actually checks."""

    key: str
    label: str
    codes: frozenset[str]


CRITERIA: tuple[Criterion, ...] = (
    Criterion(
        "paper_days",
        "At least 30 days of paper trading",
        frozenset({"no_paper_start_date", "insufficient_paper_days"}),
    ),
    Criterion(
        "paper_trades",
        "At least 30 closed paper trades",
        frozenset({"insufficient_paper_trades"}),
    ),
    Criterion(
        "backtest_sharpe",
        "A recorded backtest Sharpe of 0.5 or better, net of costs",
        frozenset({"no_backtest_sharpe_recorded", "backtest_sharpe_below_floor"}),
    ),
    Criterion(
        "realized_vs_backtest",
        "Realized results hold up against the backtest (at least half)",
        frozenset(
            {
                "no_realized_sharpe_yet",
                "realized_sharpe_not_annualizable_yet",
                "realized_sharpe_below_ratio",
            }
        ),
    ),
    Criterion(
        "slippage",
        "Realized slippage within 1.25x the backtest estimate",
        frozenset({"realized_slippage_above_ratio"}),
    ),
    Criterion(
        "no_breaker_fires",
        "No daily-loss breaker fires in the last 30 days",
        frozenset({"breaker_history_unavailable", "breaker_fires_in_window"}),
    ),
    Criterion(
        "record_recency",
        "The paper record is recent (last exit within 45 days)",
        frozenset({"paper_record_stale"}),
    ),
)

# Every reason code -> the criterion it fails. The bypass codes map to no
# criterion (they mean the gate did not run at all).
REASON_CODES: dict[str, str | None] = {
    **{c: crit.key for crit in CRITERIA for c in crit.codes},
    "mode_demo_bypass": None,
    "mode_paper_bypass": None,
    "mode_baseline_bypass": None,
}


@dataclass(slots=True, frozen=True)
class PromotionPolicy:
    """All thresholds with defended defaults (P.11.7)."""

    min_paper_days: int = 30
    min_paper_trades: int = 30
    realized_sharpe_min_ratio_to_backtest: float = 0.5
    # P.91 Batch 4 review R4 — how stale a PAPER record may be and still
    # count as evidence for a real-money promotion. 0 disables the check.
    max_paper_record_age_days: float = 45.0
    realized_slippage_max_ratio_to_backtest: float = 1.25
    no_breaker_fires: bool = True
    # Backtest sharpe required before any promotion at all (P.11.6).
    min_backtest_sharpe_net_of_costs: float = 0.5
    # P.26 — shadow-DEMO: in DEMO mode, the gate auto-passes every
    # cited strategy because there is no real capital to gate. The
    # AdaptiveLearner + IcTracker still observe the resulting trades,
    # so by the time a strategy graduates to PAPER it has been
    # learning against real (or replay) market data for 30+ days.
    bypass_in_demo: bool = True
    # P.53 — PAPER is the validation arena, not real capital. The old
    # posture required 30 paper-days + 30 paper-trades BEFORE allowing
    # a strategy to paper-trade — an unbootstrappable cycle (being
    # disabled in PAPER prevents accruing the very paper history the
    # gate demands). Paper trades risk zero real dollars; the full
    # criteria below still guard LIVE.
    bypass_in_paper: bool = True
    # P.41.H — baseline subsystem: in BASELINE mode the gate also
    # auto-passes. BASELINE runs every registered strategy on its own
    # virtual book regardless of primary mode (DEMO/PAPER/LIVE), so
    # gating it on paper history would defeat the "what would have
    # happened" goal. BASELINE trades never touch real capital and are
    # tagged `source="BASELINE"` so they don't pollute promotion math.
    bypass_in_baseline: bool = True


@dataclass(slots=True)
class PromotionDecision:
    """Returned by `can_promote`. Render in UI / log on registration."""

    allowed: bool
    reasons: list[str] = field(default_factory=list)
    realized_sharpe: float | None = None
    backtest_sharpe: float | None = None
    paper_days: int = 0
    paper_trades: int = 0
    # P.100 P0.6 — one row per criterion, already resolved to
    # pass / fail / not_evaluated, so no consumer has to parse a reason
    # string to know whether to draw a tick.
    criteria: list[dict[str, Any]] = field(default_factory=list)

    @property
    def reason_codes(self) -> list[str]:
        return [reason_code(r) for r in self.reasons]


@dataclass(slots=True, frozen=True)
class StrategyPromotionInputs:
    """Everything `PromotionGate` needs about the strategy under review.

    Constructed by the caller from `strategy_track_record` + `engine_state`.
    Passing a dataclass instead of querying the DB inline keeps this module
    pure + trivially unit-testable.
    """

    strategy_id: str
    paper_start_date: datetime | None  # None means strategy hasn't started paper
    paper_trades_count: int
    realized_sharpe: float | None
    realized_slippage_bps_p50: float | None
    backtest_sharpe: float | None
    backtest_slippage_bps_estimate: float | None
    breaker_fires_in_window: int = 0
    # P.91 Batch 4 review R3 — `realized_sharpe` above is the track record's
    # PER-TRADE figure (mean/pstdev of round-trip P&L), while
    # `backtest_sharpe` is ANNUALIZED (daily returns). Comparing them as a
    # ratio compares different units, so criterion 4 uses this field: the
    # same realized record scaled to an annual basis using the record's OWN
    # trade cadence (per_trade x sqrt(trades_per_year)). None when the span
    # is too short to imply a cadence honestly -> criterion 4 abstains
    # rather than inventing a comparison.
    realized_sharpe_annualized: float | None = None
    # P.91 Batch 4 review R4 — the LAST paper exit, so "30 paper days" can
    # mean 30 RECENT days. Without it a strategy that traded 40 days a YEAR
    # ago satisfied both the day-count and trade-count criteria on a record
    # that no longer describes current behaviour. None = unknown (no
    # recency criterion applied, the pre-review behaviour).
    paper_last_exit: datetime | None = None
    now: datetime = field(default_factory=lambda: datetime.now(UTC))
    # P.26 — current runtime mode (DEMO / PAPER / LIVE). Lets the gate
    # auto-pass cited strategies in DEMO when policy.bypass_in_demo=True.
    mode: str | None = None


# Codes that mean "this criterion could not be COMPARED", not "it failed
# on the merits". They still block promotion — you cannot promote without a
# realized record — but rendering them as a red X claims a measurement that
# was never made.
_ABSTAIN_CODES: frozenset[str] = frozenset(
    {"no_realized_sharpe_yet", "realized_sharpe_not_annualizable_yet"}
)


def build_criteria(
    reasons: list[str], evaluable: dict[str, bool] | None = None
) -> list[dict[str, Any]]:
    """One row per criterion: pass / fail / not_evaluated, plus the
    gate's own verbatim detail.

    `evaluable` says which criteria had the inputs to be judged at all;
    anything absent defaults to True. A criterion with no matching reason
    and no inputs is `not_evaluated` — NOT a tick.
    """
    by_code: dict[str, str] = {}
    for r in reasons:
        by_code.setdefault(reason_code(r), r)
    ev = evaluable or {}
    rows: list[dict[str, Any]] = []
    for crit in CRITERIA:
        hit = next((c for c in crit.codes if c in by_code), None)
        if hit is not None:
            status = "not_evaluated" if hit in _ABSTAIN_CODES else "fail"
            rows.append(
                {
                    "key": crit.key,
                    "label": crit.label,
                    "status": status,
                    "code": hit,
                    "detail": by_code[hit],
                    "blocking": True,
                }
            )
            continue
        ok = bool(ev.get(crit.key, True))
        rows.append(
            {
                "key": crit.key,
                "label": crit.label,
                "status": "pass" if ok else "not_evaluated",
                "code": None,
                "detail": None if ok else "not evaluated (no data)",
                "blocking": False,
            }
        )
    return rows


class PromotionGate:
    """Stateless evaluator. Construct once with policy, call many times."""

    def __init__(self, policy: PromotionPolicy | None = None) -> None:
        self.policy = policy or PromotionPolicy()

    def can_promote(self, inp: StrategyPromotionInputs) -> PromotionDecision:
        reasons: list[str] = []
        p = self.policy

        # P.26 — Shadow-DEMO bypass. In DEMO mode there is no real
        # capital at stake; the point of running cited strategies in
        # DEMO is exactly so the AdaptiveLearner / IcTracker / track
        # record machinery can observe their behaviour against a real
        # market feed before any PAPER capital is committed. Refusing
        # to register them at boot would defeat the whole "shadow
        # trading" purpose. Operator can still hand-disable via UI.
        if p.bypass_in_demo and (inp.mode or "").upper() == "DEMO":
            return PromotionDecision(
                allowed=True,
                reasons=["mode_demo_bypass"],
                realized_sharpe=inp.realized_sharpe,
                backtest_sharpe=inp.backtest_sharpe,
                paper_days=self._paper_days(inp),
                paper_trades=inp.paper_trades_count,
                # P.100 P0.6 — the gate did not run; claiming seven ticks
                # here would be the same lie in a different place.
                criteria=build_criteria([], dict.fromkeys(
                    (c.key for c in CRITERIA), False
                )),
            )

        # P.53 — PAPER bypass. Paper trading commits no real capital;
        # it IS the validation phase the gate's criteria measure, so
        # blocking strategies from paper-trading until they have paper
        # history was circular. The gate's full criteria still apply
        # when mode == "LIVE".
        if p.bypass_in_paper and (inp.mode or "").upper() == "PAPER":
            return PromotionDecision(
                allowed=True,
                reasons=["mode_paper_bypass"],
                realized_sharpe=inp.realized_sharpe,
                backtest_sharpe=inp.backtest_sharpe,
                paper_days=self._paper_days(inp),
                paper_trades=inp.paper_trades_count,
                # P.100 P0.6 — the gate did not run; claiming seven ticks
                # here would be the same lie in a different place.
                criteria=build_criteria([], dict.fromkeys(
                    (c.key for c in CRITERIA), False
                )),
            )

        # P.41.H — baseline subsystem bypass. Same rationale as DEMO:
        # no real capital, so the gate is irrelevant. Caller marks
        # `inp.mode = "BASELINE"` when evaluating a strategy for the
        # baseline subsystem.
        if p.bypass_in_baseline and (inp.mode or "").upper() == "BASELINE":
            return PromotionDecision(
                allowed=True,
                reasons=["mode_baseline_bypass"],
                realized_sharpe=inp.realized_sharpe,
                backtest_sharpe=inp.backtest_sharpe,
                paper_days=self._paper_days(inp),
                paper_trades=inp.paper_trades_count,
                # P.100 P0.6 — the gate did not run; claiming seven ticks
                # here would be the same lie in a different place.
                criteria=build_criteria([], dict.fromkeys(
                    (c.key for c in CRITERIA), False
                )),
            )

        # 1. Paper start date must exist + min_paper_days elapsed.
        days = self._paper_days(inp)
        if inp.paper_start_date is None:
            reasons.append("no_paper_start_date")
        elif days < p.min_paper_days:
            reasons.append(
                f"insufficient_paper_days: {days} < {p.min_paper_days}"
            )

        # 2. Trade count.
        if inp.paper_trades_count < p.min_paper_trades:
            reasons.append(
                f"insufficient_paper_trades: "
                f"{inp.paper_trades_count} < {p.min_paper_trades}"
            )

        # 3. Backtest baseline must exist + clear cost-net floor.
        if inp.backtest_sharpe is None:
            reasons.append("no_backtest_sharpe_recorded")
        elif inp.backtest_sharpe < p.min_backtest_sharpe_net_of_costs:
            reasons.append(
                f"backtest_sharpe_below_floor: "
                f"{inp.backtest_sharpe:.3f} < {p.min_backtest_sharpe_net_of_costs}"
            )

        # 4. Realized Sharpe within ratio of backtest — BOTH annualized
        #    (P.91 Batch 4 review R3: the per-trade realized figure and the
        #    annualized backtest figure are different units; comparing them
        #    directly made this criterion meaningless-and-unsatisfiable).
        _realized_ann = inp.realized_sharpe_annualized
        if _realized_ann is None and inp.realized_sharpe is None:
            reasons.append("no_realized_sharpe_yet")
        elif _realized_ann is None:
            # A per-trade Sharpe exists but too few trading DAYS to build the
            # annualized series — say so instead of comparing wrong units.
            reasons.append("realized_sharpe_not_annualizable_yet")
        elif inp.backtest_sharpe is not None and inp.backtest_sharpe > 0:
            ratio = _realized_ann / inp.backtest_sharpe
            if ratio < p.realized_sharpe_min_ratio_to_backtest:
                reasons.append(
                    f"realized_sharpe_below_ratio: "
                    f"{ratio:.3f} < {p.realized_sharpe_min_ratio_to_backtest} "
                    f"(annualized {_realized_ann:.2f} vs backtest "
                    f"{inp.backtest_sharpe:.2f})"
                )

        # 5. Realized slippage not catastrophically over budget.
        # P.100 P0.6 — `backtest_slippage_bps_estimate` is hardcoded None by
        # the inputs builder, so this comparison has NEVER run. It rendered
        # as a satisfied row regardless; it now abstains honestly.
        _slippage_evaluable = (
            inp.realized_slippage_bps_p50 is not None
            and inp.backtest_slippage_bps_estimate is not None
            and inp.backtest_slippage_bps_estimate > 0
        )
        if (
            inp.realized_slippage_bps_p50 is not None
            and inp.backtest_slippage_bps_estimate is not None
            and inp.backtest_slippage_bps_estimate > 0
        ):
            slip_ratio = (
                inp.realized_slippage_bps_p50
                / inp.backtest_slippage_bps_estimate
            )
            if slip_ratio > p.realized_slippage_max_ratio_to_backtest:
                reasons.append(
                    f"realized_slippage_above_ratio: "
                    f"{slip_ratio:.3f} > {p.realized_slippage_max_ratio_to_backtest}"
                )

        # 6. No breaker fires. P.91 Batch 4 review R5 — a NEGATIVE count is
        #    the "history unreadable" sentinel and must FAIL, not pass: an
        #    unreadable breaker history is not evidence of a clean one.
        if p.no_breaker_fires and inp.breaker_fires_in_window < 0:
            reasons.append("breaker_history_unavailable")
        elif p.no_breaker_fires and inp.breaker_fires_in_window > 0:
            reasons.append(
                f"breaker_fires_in_window: {inp.breaker_fires_in_window}"
            )

        # 7. P.91 Batch 4 review R4 — the paper record must be RECENT. A
        #    year-stale record is not evidence about current behaviour.
        if inp.paper_last_exit is not None and p.max_paper_record_age_days > 0:
            last = inp.paper_last_exit
            if last.tzinfo is None:
                last = last.replace(tzinfo=UTC)
            age_days = (inp.now - last).total_seconds() / 86400.0
            if age_days > p.max_paper_record_age_days:
                reasons.append(
                    f"paper_record_stale: last paper exit "
                    f"{age_days:.0f}d ago > {p.max_paper_record_age_days:.0f}d"
                )

        return PromotionDecision(
            allowed=len(reasons) == 0,
            reasons=reasons,
            realized_sharpe=inp.realized_sharpe,
            backtest_sharpe=inp.backtest_sharpe,
            paper_days=days,
            paper_trades=inp.paper_trades_count,
            criteria=build_criteria(
                reasons,
                {
                    "slippage": _slippage_evaluable,
                    # Criterion 4 needs BOTH an annualizable realized
                    # record and a positive backtest number to compare.
                    "realized_vs_backtest": (
                        inp.realized_sharpe_annualized is not None
                        and inp.backtest_sharpe is not None
                        and inp.backtest_sharpe > 0
                    ),
                    # Criterion 7 needs a last paper exit to age.
                    "record_recency": (
                        inp.paper_last_exit is not None
                        and p.max_paper_record_age_days > 0
                    ),
                },
            ),
        )

    @staticmethod
    def _paper_days(inp: StrategyPromotionInputs) -> int:
        if inp.paper_start_date is None:
            return 0
        delta = inp.now - inp.paper_start_date
        return max(0, delta.days)
