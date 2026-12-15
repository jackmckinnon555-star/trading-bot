"""SmartSizer — survival sizer (P.11.5 / P.11.16.3).

Wraps the legacy `RiskSizer` 4-cap chain with three additional retail-survival
disciplines:

  1. **Vol-targeting** — each trade contributes a configurable
     `target_portfolio_vol_pct` of daily portfolio variance. Multiplier
     `target_vol / realized_vol_daily`, clipped to [0.25, 4.0]. Stocks
     with high realized vol get *smaller* positions; calm names get
     larger. Sharpe lift ≈ +0.05 to +0.15 (Hurst-Ooi-Pedersen 2017).

  2. **Drawdown haircut** — at -5% portfolio drawdown size halves; at
     -10% size quarters; at -15% one-eighth. Linear interpolation
     between breakpoints. Trades a little expected return for a lot of
     recovery time when it matters most (P.11.29 derivation).

  3. **Correlation kill** — if proposed position's correlation with the
     existing book exceeds `correlation_kill` (default 0.85), refuse
     the trade entirely. Prevents accidental concentration.

After those gates the result runs through the existing `RiskSizer` 4-cap
chain so liquidity / Kelly / fixed-fractional ceilings still bind.

Finally, the cost-vs-edge gate refuses any trade whose expected gross
edge is < `min_edge_to_cost_ratio` × `CostModel.expected_total_cost_dollars`.
This is the difference between a "Sharpe 1.0 backtest" and a "Sharpe 0.3
live" — the model rejects trades whose expected friction eats their
expected alpha.

Returns `None` for any trade SmartSizer refuses; otherwise returns the
upstream `OrderPlan` (qty already floored).
"""
from __future__ import annotations

import itertools
import math
from dataclasses import dataclass, field
from typing import Literal

import structlog

from app.modules.risk.cost_model import (
    CostModel,
    CostModelInputs,
)
from app.modules.risk.sizing import (
    HistoricalStats,
    OrderPlan,
    RiskSizer,
    SizerInputs,
)

log = structlog.get_logger("risk.smart_sizer")

Side = Literal["BUY", "SELL"]


@dataclass(slots=True)
class SmartSizerInputs:
    """Everything `RiskSizer` needs PLUS the survival-discipline inputs."""

    # ── core sizer inputs ──
    symbol: str
    side: Side
    entry_price: float
    atr14: float
    equity: float
    five_day_adv_shares: float
    history: HistoricalStats

    # ── survival inputs ──
    realized_vol_20d_pct: float = 0.20  # annualized, e.g. 0.20 = 20%
    portfolio_dd_from_peak_pct: float = 0.0  # absolute, e.g. 0.07 = 7%
    correlation_with_book: float = 0.0  # max corr with any existing position

    # ── cost model inputs ──
    cost_inputs: CostModelInputs | None = None
    expected_edge_dollars: float = 0.0

    # ── P.66 — per-call risk multiplier (sleeve × micro-throttle) ──
    # The orchestrator's sleeve-relative-to-base multiplier (P.61) + the
    # per-strategy micro-throttle (P.63.D), clamped to [0,1]. SmartSizer
    # historically sized off its fixed `base_risk_per_trade_pct` and dropped
    # this entirely, so DrawdownThrottle / SleeveAllocator / LifecycleManager /
    # PerStrategyThrottle de-risking was decorative for the actual position
    # SIZE on the production (SmartSizer) path — it only shrank the cost-gate's
    # estimated_qty. Folding it into the effective pct makes those controls
    # bite. Default 1.0 = no-op (proven strategies keep their tuned sizing).
    risk_mult: float = 1.0

    # ── P.90 — strategy-intent passthrough (see SizerInputs) ──
    stop_price_override: float | None = None
    target_price_override: float | None = None
    max_hold_seconds_override: int | None = None
    apply_tier_guardrails: bool = True

    # ── P.91 — LIVE ramp: per-call BASE per-trade risk ──
    # When set, replaces `SmartSizer.base_risk_per_trade_pct` for THIS call
    # (the LiveRampAllocator's current week cap — 0.25% → 0.50% → 0.75% →
    # 1.00%). None → the configured base (DEMO/PAPER). Applied BEFORE
    # vol_mult / dd_haircut / risk_mult, so every de-risk lever shrinks
    # from here.
    #
    # P.100 C5 — this is a STARTING POINT, not a cap, and the old docstring
    # claimed otherwise. `vol_mult` (clipped to 2.0 in LIVE) could lift
    # week one's 0.25% to 0.50% of equity on a quiet-tape name with a wide
    # stop — exactly double the limit the ramp exists to impose. Use
    # `risk_pct_ceiling` below for a real ceiling.
    base_risk_pct_override: float | None = None

    # ── P.100 C5 — a genuine per-trade risk CEILING ──
    # Applied AFTER every multiplier, so nothing can lift the plan above
    # it. Deliberately a SEPARATE field from `base_risk_pct_override`,
    # which PAPER also uses: PAPER sizing must be byte-identical. Shrink-
    # only — a de-risked plan stays de-risked. None = no ceiling.
    risk_pct_ceiling: float | None = None

    # ── P.98 A3 — expected edge PER SHARE (the cost gate prices it on the
    # SIZED qty). The legacy `expected_edge_dollars` was computed by the
    # orchestrator on an `estimated_qty` that was ~half the sized order
    # while COST was priced on the real qty — the gate was inconsistent with
    # itself and never fired in 421 skips. When this is set it wins.
    expected_edge_per_share: float | None = None

    # ── P.98 A1 — notional caps inside the chain (see SizerInputs) ──
    max_position_value: float | None = None
    max_additional_notional: float | None = None

    # ── P.98 C — per-plan platform hold ceiling (see SizerInputs) ──
    max_hold_cap_seconds: int | None = None


@dataclass(slots=True)
class SmartSizer:
    """Defaults are the documented retail-realistic baseline (P.11.5)."""

    # vol-targeting
    target_portfolio_vol_pct_daily: float = 0.005  # 0.5% daily contribution
    base_risk_per_trade_pct: float = 0.005  # 0.5% per-trade risk
    vol_mult_clip_lo: float = 0.25
    vol_mult_clip_hi: float = 4.0

    # drawdown haircut breakpoints — (dd_pct_from_peak, size_multiplier)
    # interpolated linearly between adjacent points; floor at 0.10 below
    # the deepest point so we never literally refuse to size at all.
    drawdown_haircut_breakpoints: tuple[tuple[float, float], ...] = (
        (0.00, 1.00),
        (0.05, 1.00),
        (0.10, 0.50),
        (0.15, 0.25),
        (0.20, 0.10),
    )

    # correlation kill
    correlation_kill: float = 0.85

    # cost gate
    min_edge_to_cost_ratio: float = 2.0

    # P.98 D — quarter-Kelly ceiling from the strategy's REALIZED record.
    # `RiskSizer`'s own defaults stay half-Kelly at n ≥ 100 (that chain is
    # what the backtests + test_risk_sizing pin); the production SmartSizer
    # path passes these instead. The cap can only SHRINK a plan (min-of-caps)
    # and `f* ≤ 0 ⇔ expectancy ≤ 0`, which the conviction demote already
    # locks — coherent and strictly more conservative. Inactive until the
    # orchestrator supplies a `history` with n ≥ kelly_min_trades.
    kelly_cap_enabled: bool = True
    kelly_fraction: float = 0.25
    kelly_min_trades: int = 30

    # collaborators (defaulted to fresh instances if not provided)
    cost_model: CostModel = field(default_factory=CostModel)

    # ─────────────────────── public API ───────────────────────

    def size(self, inp: SmartSizerInputs) -> OrderPlan | None:
        # 1. Correlation kill — fast fail before computing anything else.
        if inp.correlation_with_book > self.correlation_kill:
            log.info(
                "smart_sizer.correlation_kill",
                symbol=inp.symbol,
                corr=inp.correlation_with_book,
                limit=self.correlation_kill,
            )
            return None

        # 2. Vol-target multiplier (capital allocation per unit risk).
        vol_mult = self._vol_target_multiplier(inp.realized_vol_20d_pct)

        # 3. Drawdown haircut.
        dd_haircut = self._drawdown_haircut(inp.portfolio_dd_from_peak_pct)

        # 4. Effective risk_per_trade_pct after both adjustments + the P.66
        # sleeve/micro-throttle multiplier (so a throttled strategy actually
        # sizes smaller — or to nothing when its sleeve is cut to 0).
        risk_mult = max(0.0, float(inp.risk_mult))
        # P.91 — the LIVE ramp's week cap replaces the configured base for
        # this call (None outside LIVE / when the ramp is unset).
        base_pct = (
            self.base_risk_per_trade_pct
            if inp.base_risk_pct_override is None
            else max(0.0, float(inp.base_risk_pct_override))
        )
        effective_pct = base_pct * vol_mult * dd_haircut * risk_mult
        # P.100 C5 — the LIVE ramp binds LAST, as a ceiling. Shrink-only:
        # `min` can never lift a plan the de-risk levers already cut.
        ceiling = inp.risk_pct_ceiling
        if ceiling is not None:
            capped = min(effective_pct, max(0.0, float(ceiling)))
            if capped < effective_pct:
                log.info(
                    "smart_sizer.risk_ceiling_bound",
                    symbol=inp.symbol,
                    was=round(effective_pct, 6),
                    ceiling=round(float(ceiling), 6),
                )
            effective_pct = capped
        if effective_pct <= 0:
            log.info(
                "smart_sizer.effective_pct_zero",
                vol_mult=vol_mult,
                dd_haircut=dd_haircut,
                risk_mult=risk_mult,
                risk_pct_ceiling=ceiling,
            )
            return None

        # 5. Run the legacy min-of-caps chain at the adjusted percentage.
        # P.98 D — quarter-Kelly at n ≥ 30 on the production path (the
        # RiskSizer class defaults are untouched for every other caller).
        legacy = RiskSizer(
            risk_per_trade_pct=effective_pct,
            kelly_fraction=self.kelly_fraction,
            kelly_min_trades=self.kelly_min_trades,
        )
        legacy_inputs = SizerInputs(
            symbol=inp.symbol,
            side=inp.side,
            entry_price=inp.entry_price,
            atr14=inp.atr14,
            equity=inp.equity,
            five_day_adv_shares=inp.five_day_adv_shares,
            history=inp.history if self.kelly_cap_enabled else HistoricalStats(),
            # P.90 — strategy-intent passthrough (designed levels + horizon).
            stop_price_override=inp.stop_price_override,
            target_price_override=inp.target_price_override,
            max_hold_seconds_override=inp.max_hold_seconds_override,
            apply_tier_guardrails=inp.apply_tier_guardrails,
            # P.98 A1 — notional caps trim inside the chain.
            max_position_value=inp.max_position_value,
            max_additional_notional=inp.max_additional_notional,
            # P.98 C — per-plan platform hold ceiling.
            max_hold_cap_seconds=inp.max_hold_cap_seconds,
        )
        plan = legacy.size(legacy_inputs)
        if plan is None:
            return None

        # 6. Cost-vs-edge gate. Only check when caller provided cost inputs
        # AND a positive expected edge — backtests/replays without cost
        # inputs simply skip this gate.
        # P.98 A3 — when the caller supplies the edge PER SHARE, price it on
        # the SIZED qty so EDGE and COST describe the same order (the gate
        # keeps its `> 0` skip semantics and its 2.0× min_ratio — only the
        # qty inconsistency is removed, so the verdict is invariant to the
        # vol_mult / dd_haircut / risk_mult that shrank the plan).
        edge_dollars = float(inp.expected_edge_dollars or 0.0)
        if inp.expected_edge_per_share is not None:
            edge_dollars = float(inp.expected_edge_per_share) * float(plan.qty)
        if inp.cost_inputs is not None and edge_dollars > 0:
            cost_inputs_with_qty = self._with_qty(inp.cost_inputs, plan.qty)
            cost = self.cost_model.estimate(cost_inputs_with_qty)
            cleared = self.cost_model.edge_clears_costs(
                expected_edge_dollars=edge_dollars,
                cost=cost,
                min_ratio=self.min_edge_to_cost_ratio,
            )
            if not cleared:
                log.info(
                    "smart_sizer.edge_below_costs",
                    symbol=inp.symbol,
                    edge=edge_dollars,
                    qty=plan.qty,
                    cost_dollars=cost.expected_total_cost_dollars,
                    min_ratio=self.min_edge_to_cost_ratio,
                )
                return None

        return plan

    def estimate(
        self, inp: SmartSizerInputs
    ) -> dict[str, float]:
        """Diagnostic — returns the per-step multipliers without sizing.
        Useful for UI panels and audit logs."""
        vol_mult = self._vol_target_multiplier(inp.realized_vol_20d_pct)
        dd_haircut = self._drawdown_haircut(inp.portfolio_dd_from_peak_pct)
        # P.100 C5 — mirror `size()` exactly: the base override and the
        # ceiling BOTH apply here, so the diagnostic the operator reads can
        # never disagree with the decision that was made. (It previously
        # ignored `base_risk_pct_override` too, so a LIVE ramp plan read as
        # if it had been sized at the configured base.)
        base_pct = (
            self.base_risk_per_trade_pct
            if inp.base_risk_pct_override is None
            else max(0.0, float(inp.base_risk_pct_override))
        )
        eff = base_pct * vol_mult * dd_haircut * max(0.0, float(inp.risk_mult))
        if inp.risk_pct_ceiling is not None:
            eff = min(eff, max(0.0, float(inp.risk_pct_ceiling)))
        return {
            "vol_mult": round(vol_mult, 4),
            "drawdown_haircut": round(dd_haircut, 4),
            "risk_mult": round(max(0.0, float(inp.risk_mult)), 4),
            "base_risk_per_trade_pct": round(base_pct, 6),
            "risk_pct_ceiling": (
                None if inp.risk_pct_ceiling is None
                else round(float(inp.risk_pct_ceiling), 6)
            ),
            "effective_risk_per_trade_pct": round(eff, 6),
            "correlation_kill_engaged": bool(
                inp.correlation_with_book > self.correlation_kill
            ),
        }

    # ─────────────────────── pieces ───────────────────────

    def _vol_target_multiplier(self, realized_vol_annualized: float) -> float:
        """Convert annualized realized vol to daily, then divide target.

        Returns the multiplier on `base_risk_per_trade_pct`. Clipped to
        `[vol_mult_clip_lo, vol_mult_clip_hi]` so we never produce absurd
        sizes when realized vol is anomalously tiny or huge.
        """
        if realized_vol_annualized <= 0 or math.isnan(realized_vol_annualized):
            return 1.0  # no info → don't double-penalize via vol-target
        daily_vol = realized_vol_annualized / math.sqrt(252.0)
        if daily_vol <= 1e-9:
            return self.vol_mult_clip_hi
        raw = self.target_portfolio_vol_pct_daily / daily_vol
        return max(self.vol_mult_clip_lo, min(self.vol_mult_clip_hi, raw))

    def _drawdown_haircut(self, dd_from_peak_pct: float) -> float:
        """Linear interpolation between breakpoints.

        Negative dd values clamp to 0 (no drawdown → full size).
        Past the deepest breakpoint, hold at that breakpoint's multiplier
        (don't go below it — keeps a floor under the strategy).
        """
        dd = max(0.0, dd_from_peak_pct)
        bps = self.drawdown_haircut_breakpoints
        if dd <= bps[0][0]:
            return bps[0][1]
        if dd >= bps[-1][0]:
            return bps[-1][1]
        # Find the bracketing pair and linearly interpolate.
        for (x0, y0), (x1, y1) in itertools.pairwise(bps):
            if x0 <= dd <= x1:
                if x1 == x0:
                    return y0
                t = (dd - x0) / (x1 - x0)
                return y0 + t * (y1 - y0)
        return bps[-1][1]  # fallback (shouldn't reach)

    @staticmethod
    def _with_qty(template: CostModelInputs, qty: int) -> CostModelInputs:
        """Return a new CostModelInputs with `qty` filled from the sized plan."""
        return CostModelInputs(
            symbol=template.symbol,
            qty=qty,
            entry_price=template.entry_price,
            side=template.side,
            spread_bps_p50_5min=template.spread_bps_p50_5min,
            adv_5d_dollars=template.adv_5d_dollars,
            is_options=template.is_options,
            is_short=template.is_short,
            holding_days_estimate=template.holding_days_estimate,
            data_plan=template.data_plan,
        )
