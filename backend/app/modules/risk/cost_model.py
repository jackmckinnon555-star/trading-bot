"""CostModel — the cynicism gate for every backtest and live submit.

Per pivot plan §P.11.4 / §P.11.16.2, every strategy proposal is priced
against this model so we refuse trades whose expected edge does not clear
expected friction by a configurable ratio.

Layers modelled (round-trip = entry + exit):

  1. Base slippage:           5.0 bps (data-vendor / venue baseline).
  2. IEX-feed latency penalty: 3.0 bps when data_plan == "BASIC". Removed
     when on Algo Trader Plus / Elite (full SIP feed).
  3. Spread crossing:          0.5 × median 5-min spread (we cross half
     the spread on average for marketable orders).
  4. Market impact:            2.0 bps per 1% of 5-day ADV the order
     consumes. Linear small-cap approximation.
  5. Commissions:              $0 stocks, $0.65/contract options.
  6. Borrow:                   short_borrow_apy × notional × (days/365)
     when shorting. Default 2% APY baseline.
  7. Tax drag:                 reported separately (applies to net P&L,
     not gross slippage). Short-term 30%, long-term 15%.

Outputs are intentionally split:

  - `expected_slippage_bps_round_trip`  — slippage layers (1-4) in bps.
  - `expected_commission_dollars`       — commissions in $.
  - `expected_borrow_dollars`           — borrow carry in $.
  - `expected_tax_drag_dollars`         — info only; do NOT subtract from
    pre-trade edge — tax applies to net P&L. Backtests that net costs
    pre-tax + apply tax once at year-end produce the operator-facing
    after-tax number.
  - `expected_total_cost_dollars`       — slippage + commission + borrow
    (NOT including tax drag, which is post-net).
  - `expected_total_cost_bps`           — same in bps over notional.
  - `cost_breakdown`                    — per-component dollars for logs.

Citations + assumptions live in pivot plan P.11.13 (backtest pitfalls)
and P.11.26 (Alpaca data quirks). The defaults below trace back to:

  - Base slippage 5 bps:        Hurst, Ooi, Pedersen 2017 retail bands.
  - IEX latency 3 bps:          Heston-Sadka 2008 + Alpaca docs (Apr-26).
  - Spread crossing 0.5×:       Almgren-Chriss 2000 (textbook execution).
  - Impact 2 bps/%ADV:           Empirical retail fit — Frazzini, Israel,
                                 Moskowitz 2018.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

Side = Literal["BUY", "SELL"]
DataPlan = Literal["BASIC", "ALGO_TRADER_PLUS", "ELITE"]

# P.82 — liquidity scaling for the flat base+latency slippage floor. The
# 5+3 bps constants were calibrated for mid-cap retail MARKET orders on
# delayed data, BEFORE P.70.B switched entries to marketable LIMITs (which
# cap the fill price, converting latency risk into non-fill risk). Charging
# that flat floor to SPY — measured live IEX median spread 1.34 bps,
# ~$30B/day ADV (July 20 2026 samples; see risk/liquidity_ref.py) —
# overstated ultra-liquid ETF friction ~4-5×, while the flat 4 bps spread
# default UNDERSTATED small-caps (LCID measured 13.5 bps). Execution cost
# declining with liquidity is standard microstructure (Almgren-Chriss 2000;
# Frazzini, Israel, Moskowitz 2018). The scale applies ONLY to the
# base+latency floor — the spread-crossing + impact layers already price
# per-symbol liquidity when given real inputs. Mid/small-cap behavior is
# UNCHANGED (scale 1.0 below $100M ADV).
ULTRA_LIQUID_ADV_DOLLARS: float = 1e9
LIQUID_ADV_DOLLARS: float = 1e8
ULTRA_LIQUID_FLOOR_SCALE: float = 0.2
LIQUID_FLOOR_SCALE: float = 0.6


# ───────────────────────── inputs / outputs ─────────────────────────


@dataclass(slots=True)
class CostModelInputs:
    """Per-trade inputs — all the variables that determine friction."""

    symbol: str
    qty: int
    entry_price: float
    side: Side = "BUY"
    spread_bps_p50_5min: float = 4.0  # benign liquid-name baseline
    adv_5d_dollars: float = 50_000_000.0  # ~mid-cap default
    is_options: bool = False
    is_short: bool = False
    holding_days_estimate: float = 1.0  # may be fractional (e.g. 0.5 day)
    data_plan: DataPlan = "BASIC"


@dataclass(slots=True)
class CostModelOutputs:
    """Decomposed cost estimate. All slippage layers are bps over notional."""

    expected_slippage_bps_round_trip: float
    expected_commission_dollars: float
    expected_borrow_dollars: float
    expected_tax_drag_dollars: float
    expected_total_cost_dollars: float  # excl. tax (tax applies post-net)
    expected_total_cost_bps: float  # excl. tax
    cost_breakdown: dict[str, float] = field(default_factory=dict)


# ────────────────────────── the model ──────────────────────────


@dataclass(slots=True)
class CostModel:
    """Defaults are the documented retail-realistic baseline.

    Override per-tenant via tenants.metadata_json (P.11.23).
    """

    base_slippage_bps: float = 5.0
    iex_latency_penalty_bps: float = 3.0
    spread_crossing_factor: float = 0.5
    market_impact_bps_per_pct_adv: float = 2.0
    short_borrow_apy: float = 0.02
    options_per_contract: float = 0.65
    short_term_tax_rate: float = 0.30
    long_term_tax_rate: float = 0.15
    long_term_threshold_days: int = 365

    # Hard cap on the impact cost so we don't model >200 bps for a single
    # trade — at that point the strategy should be refusing the size.
    market_impact_cap_bps: float = 75.0

    # ─────────────────────── public API ───────────────────────

    def estimate(self, inp: CostModelInputs) -> CostModelOutputs:
        """Return decomposed friction estimate for one round-trip trade."""
        notional = max(0.0, inp.qty * inp.entry_price)

        slippage_bps, breakdown = self._slippage_components(inp, notional)
        slippage_dollars = self._bps_to_dollars(slippage_bps, notional)

        commission_dollars = self._commission(inp)
        borrow_dollars = self._borrow(inp, notional)

        # Tax is computed for visibility; callers add it to *net* P&L,
        # not to per-trade friction.
        tax_dollars = self._tax_drag(inp, notional)

        total_dollars = slippage_dollars + commission_dollars + borrow_dollars
        total_bps = self._dollars_to_bps(total_dollars, notional)

        breakdown.update(
            slippage_dollars=round(slippage_dollars, 4),
            commission_dollars=round(commission_dollars, 4),
            borrow_dollars=round(borrow_dollars, 4),
            tax_drag_dollars=round(tax_dollars, 4),
            total_dollars_excl_tax=round(total_dollars, 4),
            notional_dollars=round(notional, 4),
        )

        return CostModelOutputs(
            expected_slippage_bps_round_trip=round(slippage_bps, 4),
            expected_commission_dollars=round(commission_dollars, 4),
            expected_borrow_dollars=round(borrow_dollars, 4),
            expected_tax_drag_dollars=round(tax_dollars, 4),
            expected_total_cost_dollars=round(total_dollars, 4),
            expected_total_cost_bps=round(total_bps, 4),
            cost_breakdown=breakdown,
        )

    def annualize_drag(
        self,
        *,
        trades_per_year: int,
        avg_notional_dollars: float,
        avg_round_trip_bps: float,
        avg_commission_dollars: float = 0.0,
        avg_borrow_dollars: float = 0.0,
    ) -> dict[str, float]:
        """Aggregate annual cost drag for a hypothetical strategy run.

        Used by backtest harness + monthly_report to surface gross-vs-net.
        Returns dict with annual_dollars, annual_bps_of_capital, and the
        per-component split.
        """
        slippage_dollars = (
            self._bps_to_dollars(avg_round_trip_bps, avg_notional_dollars)
            * trades_per_year
        )
        commission_dollars = avg_commission_dollars * trades_per_year
        borrow_dollars = avg_borrow_dollars * trades_per_year
        annual_dollars = slippage_dollars + commission_dollars + borrow_dollars

        # Express as bps of *deployed capital* — assume avg notional is one
        # outstanding position; total capital ≈ avg_notional. Operator can
        # scale if running a multi-position book.
        capital = max(1.0, avg_notional_dollars)
        annual_bps = (annual_dollars / capital) * 1e4

        return {
            "annual_dollars": round(annual_dollars, 2),
            "annual_bps_of_capital": round(annual_bps, 2),
            "slippage_dollars": round(slippage_dollars, 2),
            "commission_dollars": round(commission_dollars, 2),
            "borrow_dollars": round(borrow_dollars, 2),
            "trades_per_year": trades_per_year,
        }

    # ─────────────────────── slippage layers ───────────────────────

    @staticmethod
    def _liquidity_floor_scale(adv_5d_dollars: float) -> float:
        """P.82 — scale for the flat base+latency floor by liquidity tier
        (module constants below; annotated class attributes are forbidden
        on this slots dataclass — they'd become fields)."""
        if adv_5d_dollars >= ULTRA_LIQUID_ADV_DOLLARS:
            return ULTRA_LIQUID_FLOOR_SCALE
        if adv_5d_dollars >= LIQUID_ADV_DOLLARS:
            return LIQUID_FLOOR_SCALE
        return 1.0

    def _slippage_components(
        self, inp: CostModelInputs, notional: float
    ) -> tuple[float, dict[str, float]]:
        """Sum the four slippage layers; return total bps + per-layer breakdown."""
        floor_scale = self._liquidity_floor_scale(inp.adv_5d_dollars)
        base = self.base_slippage_bps * floor_scale

        latency = (
            self.iex_latency_penalty_bps * floor_scale
            if inp.data_plan == "BASIC"
            else 0.0
        )

        spread_cost = max(0.0, inp.spread_bps_p50_5min) * self.spread_crossing_factor

        # Market impact: order_notional / 5d ADV → percent of ADV.
        if inp.adv_5d_dollars > 0 and notional > 0:
            pct_of_adv = (notional / inp.adv_5d_dollars) * 100.0
            impact = min(
                self.market_impact_cap_bps,
                self.market_impact_bps_per_pct_adv * pct_of_adv,
            )
        else:
            # No ADV info — fall back to a conservative impact estimate so
            # we do not silently treat unknown-liquidity names as free.
            impact = self.market_impact_cap_bps if notional > 0 else 0.0

        total = base + latency + spread_cost + impact
        breakdown = {
            "slippage_base_bps": round(base, 4),
            "slippage_iex_latency_bps": round(latency, 4),
            "slippage_spread_crossing_bps": round(spread_cost, 4),
            "slippage_market_impact_bps": round(impact, 4),
            "slippage_liquidity_floor_scale": round(floor_scale, 4),
            "slippage_total_bps": round(total, 4),
        }
        return total, breakdown

    def _commission(self, inp: CostModelInputs) -> float:
        if inp.is_options:
            return max(0, inp.qty) * self.options_per_contract
        return 0.0  # equities are commission-free at Alpaca

    def _borrow(self, inp: CostModelInputs, notional: float) -> float:
        if not inp.is_short:
            return 0.0
        days = max(0.0, inp.holding_days_estimate)
        return notional * self.short_borrow_apy * (days / 365.0)

    def _tax_drag(self, inp: CostModelInputs, notional: float) -> float:
        """Estimate tax drag IF this trade closes profitably.

        This is computed at expected_edge_dollars time by callers — here
        we surface the *rate* applied to a hypothetical 1 bps gross gain
        so backtest reports can show "after-tax / pre-tax" ratio. Callers
        with realized P&L should multiply rate × P&L themselves.
        """
        rate = (
            self.long_term_tax_rate
            if inp.holding_days_estimate >= self.long_term_threshold_days
            else self.short_term_tax_rate
        )
        # Express as the dollar drag on a 1 bps gross gain over notional;
        # this lets callers scale linearly to whatever gross they expect.
        one_bps_dollars = notional * 1e-4
        return one_bps_dollars * rate

    # ─────────────────────── helpers ───────────────────────

    @staticmethod
    def _bps_to_dollars(bps: float, notional: float) -> float:
        return notional * (bps / 1e4)

    @staticmethod
    def _dollars_to_bps(dollars: float, notional: float) -> float:
        if notional <= 0:
            return 0.0
        return (dollars / notional) * 1e4

    # ─────────────────────── convenience ───────────────────────

    def edge_clears_costs(
        self,
        *,
        expected_edge_dollars: float,
        cost: CostModelOutputs,
        min_ratio: float = 2.0,
    ) -> bool:
        """SmartSizer + PromotionGate gate: refuse trades whose expected
        gross edge is < `min_ratio` × total expected friction.

        The default 2.0× ratio leaves margin for cost-model error: at 1.0×
        we are gambling that our friction estimate is exactly right.
        """
        if expected_edge_dollars <= 0:
            return False
        return expected_edge_dollars >= min_ratio * cost.expected_total_cost_dollars
