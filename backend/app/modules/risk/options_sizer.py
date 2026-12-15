"""Options sizer — defined-risk credit spread sizing.

Per pivot plan §P.13.5 / §P.D. The math is honest:

    max_loss_per_spread = (strike_width - net_credit) * 100
    contracts            = floor(max_loss_dollars / max_loss_per_spread)

`max_loss_dollars` is bounded by SmartSizer's per-trade-risk-pct so a
gap event can't take more than 0.5% of equity per spread by default.

Routes through `CostModel` with `is_options=True` so the per-contract
commission ($0.65 default × n_legs × contracts) is included in expected
costs and the cost-vs-edge gate behaves correctly.

Returns `None` when:
  - net_credit <= 0 (would be a debit spread, not what this strategy does)
  - strike_width <= 0 (degenerate spread)
  - max_loss_per_spread <= 0 (credit >= width — arbitrage; sanity-fail)
  - computed contract count < 1
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

import structlog

from app.modules.risk.cost_model import CostModel

log = structlog.get_logger("risk.options_sizer")


SpreadKind = Literal["call_credit", "put_credit", "iron_condor"]


@dataclass(slots=True)
class OptionsSpreadInputs:
    """Inputs for sizing one defined-risk credit spread.

    `strike_width` is in *underlying-price* units (e.g. $5 for a 200/205
    call spread). `net_credit` is the per-spread credit collected (also
    in price units, NOT dollars — multiply by 100×contracts to get the
    dollar credit on the position).
    """
    underlying: str
    spread_kind: SpreadKind
    strike_width: float            # e.g. 5.0
    net_credit: float              # per-spread, e.g. 1.40
    equity: float
    risk_per_trade_pct: float = 0.005  # 0.5% of equity default
    multiplier: int = 100
    n_legs: int = 2                # 2 for vertical, 4 for iron condor


@dataclass(slots=True)
class OptionsSizerOutput:
    contracts: int
    max_loss_dollars: float        # total max loss across all contracts
    net_credit_dollars: float      # total credit collected
    max_loss_per_spread: float     # (width - credit) * multiplier
    rationale: str


class OptionsSizer:
    """Stateless helper. Construct once, call `size()` per proposal."""

    def __init__(
        self,
        *,
        cost_model: CostModel | None = None,
        # Hard ceiling on credit/width ratio — anything above 0.55 is
        # rejected as "richening" (you collected too much premium relative
        # to width, suggesting the model has badly mispriced the legs).
        max_credit_to_width_ratio: float = 0.55,
        # Floor on credit/width — anything below this isn't worth the
        # commission + slippage. Default 0.10 = collect at least 10% of
        # the width as premium.
        min_credit_to_width_ratio: float = 0.10,
    ):
        self.cost_model = cost_model or CostModel()
        self.max_credit_to_width_ratio = max_credit_to_width_ratio
        self.min_credit_to_width_ratio = min_credit_to_width_ratio

    def size(self, inp: OptionsSpreadInputs) -> OptionsSizerOutput | None:
        # Sanity gates first.
        if inp.strike_width <= 0:
            log.warning("options_sizer.bad_width", width=inp.strike_width)
            return None
        if inp.net_credit <= 0:
            log.warning("options_sizer.non_credit", credit=inp.net_credit)
            return None
        ratio = inp.net_credit / inp.strike_width
        if ratio < self.min_credit_to_width_ratio:
            log.info(
                "options_sizer.credit_too_thin",
                ratio=round(ratio, 3),
                min=self.min_credit_to_width_ratio,
            )
            return None
        if ratio > self.max_credit_to_width_ratio:
            log.warning(
                "options_sizer.credit_suspiciously_rich",
                ratio=round(ratio, 3),
                max=self.max_credit_to_width_ratio,
            )
            return None

        max_loss_per_spread = (inp.strike_width - inp.net_credit) * inp.multiplier
        if max_loss_per_spread <= 0:
            log.warning(
                "options_sizer.zero_max_loss",
                width=inp.strike_width,
                credit=inp.net_credit,
            )
            return None

        # Per-trade dollar risk budget.
        risk_dollars = inp.equity * inp.risk_per_trade_pct
        contracts = math.floor(risk_dollars / max_loss_per_spread)
        if contracts < 1:
            log.info(
                "options_sizer.too_small",
                risk=risk_dollars,
                max_loss_per_spread=max_loss_per_spread,
            )
            return None

        total_max_loss = contracts * max_loss_per_spread
        total_credit = contracts * inp.net_credit * inp.multiplier

        return OptionsSizerOutput(
            contracts=contracts,
            max_loss_dollars=round(total_max_loss, 2),
            net_credit_dollars=round(total_credit, 2),
            max_loss_per_spread=round(max_loss_per_spread, 2),
            rationale=(
                f"{inp.spread_kind} {inp.underlying} "
                f"width=${inp.strike_width:.2f} credit=${inp.net_credit:.2f} "
                f"({ratio:.0%}) → {contracts}× contracts; "
                f"max_loss=${total_max_loss:.2f}"
            ),
        )

    def expected_commissions(
        self, *, contracts: int, n_legs: int = 2
    ) -> float:
        """Per-contract × n-legs × commission. Round-trip = 2× since we
        eventually close the spread."""
        per_contract = self.cost_model.options_per_contract
        return contracts * n_legs * per_contract * 2.0

    def edge_clears_costs(
        self, *, output: OptionsSizerOutput, n_legs: int = 2
    ) -> bool:
        """Return True iff expected credit covers commissions with
        margin — the absolute minimum sanity check before submitting."""
        commissions = self.expected_commissions(
            contracts=output.contracts, n_legs=n_legs
        )
        # 3× commission cushion so commission-driven losses are unlikely.
        return output.net_credit_dollars >= 3.0 * commissions
