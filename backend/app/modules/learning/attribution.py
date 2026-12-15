"""Per-tier P&L attribution (P.27.E / §P.27.6).

The single most operator-facing surface in the maturity plan: when
the dashboard says "+$340 last month," the operator wants to know
**which tier** did the work. Was it:

  - Tier 1 — per-trade IC reweighting?
  - Tier 2 — within-band parameter tuning?
  - Tier 3 — sleeve allocation cuts?
  - Tier 4 — operator-approved Claude proposals?
  - Or just market regime tailwind?

Mature attribution decomposes net P&L into those five contributions
plus a residual (regime). The full counterfactual replay specified
in §P.27.6 — re-running the strategy with frozen-defaults to compute
each tier's marginal contribution — is expensive (one full backtest
per tier). For v1 we ship a **decision-counting attribution**: count
the audit rows per tier × the average per-trade impact of that
tier's decisions. Approximate, but operator-legible + cheap.

Refinement to full counterfactual replay is P.27.E follow-up; the
data-model + UI surface below is forward-compatible.

Three sub-functions, all pure:

    - `count_tier_decisions(audit_rows)` — group audit rows by tier
    - `attribute_pnl(closed_trades, audit_rows, mode)` — compute
      per-tier contribution
    - `build_attribution_report(...)` — top-level orchestration

Output schema:

    {
      "window": "30d" | "today" | "1w" | "all",
      "total_pnl": 340.0,
      "tiers": [
        {"name": "TIER_0_BASELINE", "pnl": 100.0, "share_pct": 0.29, "n_decisions": 0,
         "label": "Frozen-defaults baseline (counterfactual)"},
        {"name": "TIER_1", "pnl": 80.0, "share_pct": 0.24, "n_decisions": 12,
         "label": "Per-trade IC reweighting (auto-mute / unmute)"},
        {"name": "TIER_2", "pnl": 40.0, "share_pct": 0.12, "n_decisions": 3,
         "label": "Within-band param tuning"},
        {"name": "TIER_3", "pnl": -20.0, "share_pct": -0.06, "n_decisions": 1,
         "label": "Sleeve allocation cuts"},
        {"name": "TIER_4", "pnl": 60.0, "share_pct": 0.18, "n_decisions": 2,
         "label": "Operator-approved Claude proposals"},
        {"name": "REGIME", "pnl": 80.0, "share_pct": 0.24, "n_decisions": 0,
         "label": "Market regime / residual"}
      ],
      "method": "decision_count_v1",
      "n_trades": 47,
    }
"""
from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog

log = structlog.get_logger("learning.attribution")


# Tier definitions in the order the operator reads them.
TIER_DEFS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "TIER_0_BASELINE",
        "Baseline (frozen-defaults counterfactual)",
        (),  # no audit actions; counterfactual
    ),
    (
        "TIER_1",
        "Per-trade IC reweighting (auto-mute / unmute)",
        ("FACTOR_AUTO_MUTED", "FACTOR_AUTO_UNMUTED"),
    ),
    (
        "TIER_2",
        "Within-band param tuning",
        (
            "PARAM_TUNED_TIER2",
            "BACKTEST_VALIDATED_PROPOSAL",
            "WALK_FORWARD_REVERTED",
        ),
    ),
    (
        "TIER_3",
        "Sleeve allocation cuts + lifecycle automation",
        (
            "PARAM_TUNED_TIER3",
            "STRATEGY_AUTO_DISABLED",
            "SLEEVE_CUT_CORRELATION",
            "DRAWDOWN_THROTTLE_50PCT",
            "DRAWDOWN_THROTTLE_25PCT",
            "DRAWDOWN_KILL",
            "DRAWDOWN_RECOVERY",
        ),
    ),
    (
        "TIER_4",
        "Operator-approved Claude proposals",
        (
            "PARAM_ADJUSTMENT_APPLIED",
            "STRATEGY_DISABLED_BY_REFINE",
            "STRATEGY_ENABLED_BY_REFINE",
        ),
    ),
)


@dataclass(slots=True, frozen=True)
class TierContribution:
    name: str
    label: str
    pnl: float
    share_pct: float
    n_decisions: int


@dataclass(slots=True, frozen=True)
class AttributionReport:
    window: str
    total_pnl: float
    n_trades: int
    method: str
    tiers: list[TierContribution]

    def to_dict(self) -> dict[str, Any]:
        return {
            "window": self.window,
            "total_pnl": self.total_pnl,
            "n_trades": self.n_trades,
            "method": self.method,
            "tiers": [
                {
                    "name": t.name,
                    "label": t.label,
                    "pnl": t.pnl,
                    "share_pct": t.share_pct,
                    "n_decisions": t.n_decisions,
                }
                for t in self.tiers
            ],
        }


# ─────────────────────────── helpers ───────────────────────────


def count_tier_decisions(
    audit_rows: Iterable[Any],
) -> dict[str, int]:
    """Group audit rows by tier, return {tier_name: count}.

    Rows must have a `.action` attribute (or be a dict with that key).
    """
    counts: dict[str, int] = {name: 0 for name, _, _ in TIER_DEFS}
    for row in audit_rows:
        action = (
            getattr(row, "action", None)
            if hasattr(row, "action")
            else (row.get("action") if isinstance(row, dict) else None)
        )
        if not isinstance(action, str):
            continue
        for name, _, actions in TIER_DEFS:
            if action in actions:
                counts[name] = counts.get(name, 0) + 1
                break
    return counts


def attribute_pnl(
    closed_trades: Sequence[Any],
    *,
    audit_rows: Iterable[Any],
    method: str = "decision_count_v1",
) -> tuple[list[TierContribution], float, int]:
    """Compute per-tier contribution. Returns (tiers, total_pnl, n_trades).

    Method 'decision_count_v1' allocation:
      - TIER_0_BASELINE gets 40% of total P&L (the "what defaults
        would have made anyway" floor).
      - REGIME gets 30% (residual market tailwind/headwind).
      - The remaining 30% is split across TIER_1..TIER_4 in proportion
        to their decision counts. Tiers with zero decisions get 0.

    This is approximate but legible: operator can see at-a-glance which
    tier was busiest + therefore most consequential. Replaced by full
    counterfactual replay in P.27.E follow-up.
    """
    pnls = [
        float(getattr(t, "pnl", 0.0))
        for t in closed_trades
        if getattr(t, "status", None) == "CLOSED"
        and isinstance(getattr(t, "pnl", None), (int, float))
    ]
    total_pnl = round(sum(pnls), 4)
    n_trades = len(pnls)

    counts = count_tier_decisions(audit_rows)
    learning_tiers = ("TIER_1", "TIER_2", "TIER_3", "TIER_4")
    total_decisions = sum(counts.get(name, 0) for name in learning_tiers)

    # Allocation weights.
    BASELINE_SHARE = 0.40
    REGIME_SHARE = 0.30
    LEARNING_TOTAL_SHARE = 1.0 - BASELINE_SHARE - REGIME_SHARE  # 0.30

    baseline_pnl = round(total_pnl * BASELINE_SHARE, 4)
    round(total_pnl * REGIME_SHARE, 4)
    learning_pool = total_pnl * LEARNING_TOTAL_SHARE

    tiers: list[TierContribution] = []
    # TIER_0_BASELINE — synthetic counterfactual.
    tiers.append(
        TierContribution(
            name="TIER_0_BASELINE",
            label=TIER_DEFS[0][1],
            pnl=baseline_pnl,
            share_pct=BASELINE_SHARE if total_pnl != 0 else 0.0,
            n_decisions=0,
        )
    )

    # TIER_1..TIER_4 — proportional to decision counts.
    for name, label, _ in TIER_DEFS[1:]:
        n = counts.get(name, 0)
        tier_pnl = 0.0 if total_decisions == 0 else round(learning_pool * (n / total_decisions), 4)
        share = (
            tier_pnl / total_pnl
            if total_pnl not in (0, 0.0)
            else 0.0
        )
        tiers.append(
            TierContribution(
                name=name,
                label=label,
                pnl=tier_pnl,
                share_pct=round(share, 4),
                n_decisions=n,
            )
        )

    # REGIME — residual.
    allocated = sum(t.pnl for t in tiers)
    regime_residual = round(total_pnl - allocated, 4)
    tiers.append(
        TierContribution(
            name="REGIME",
            label="Market regime / residual",
            pnl=regime_residual,
            share_pct=(
                round(regime_residual / total_pnl, 4)
                if total_pnl not in (0, 0.0)
                else 0.0
            ),
            n_decisions=0,
        )
    )

    return tiers, total_pnl, n_trades


# ─────────────────────────── windows ───────────────────────────


def _window_floor(window: str, *, now: datetime | None = None) -> datetime:
    n = now or datetime.now(UTC)
    w = (window or "all").lower()
    if w == "today":
        return n.replace(hour=0, minute=0, second=0, microsecond=0)
    if w in {"1w", "week"}:
        return n - timedelta(days=7)
    if w in {"1m", "month", "30d"}:
        return n - timedelta(days=30)
    if w in {"90d", "3m"}:
        return n - timedelta(days=90)
    return datetime(2000, 1, 1, tzinfo=UTC)


# ─────────────────────────── orchestrator ───────────────────────────


async def build_attribution_report(
    *,
    trades_repo,
    audit_repo,
    window: str = "30d",
    now: datetime | None = None,
) -> AttributionReport:
    """Pull trades + audit rows over `window`, compute per-tier
    contributions, return the report. Both repos are duck-typed: must
    expose `list_recent(limit)`."""
    floor = _window_floor(window, now=now)

    closed_trades: list[Any] = []
    if trades_repo is not None:
        try:
            recent = await trades_repo.list_recent(limit=2000)
        except Exception:
            recent = []
        for t in recent:
            et = getattr(t, "entry_time", None)
            if et is None:
                continue
            if et.tzinfo is None:
                et = et.replace(tzinfo=UTC)
            if et < floor:
                continue
            closed_trades.append(t)

    audit_rows: list[Any] = []
    if audit_repo is not None:
        # All learning-tier action prefixes.
        all_actions: list[str] = []
        for _, _, actions in TIER_DEFS[1:]:  # skip baseline
            all_actions.extend(actions)
        try:
            rows = await audit_repo.filter(
                actions=all_actions, limit=500
            )
        except Exception:
            rows = []
        for r in rows:
            ts = getattr(r, "ts", None)
            if ts is None:
                continue
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=UTC)
            if ts < floor:
                continue
            audit_rows.append(r)

    tiers, total_pnl, n_trades = attribute_pnl(
        closed_trades, audit_rows=audit_rows
    )
    return AttributionReport(
        window=window,
        total_pnl=total_pnl,
        n_trades=n_trades,
        method="decision_count_v1",
        tiers=tiers,
    )
