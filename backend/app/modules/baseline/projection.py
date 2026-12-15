"""Multi-capital projection for the BASELINE weekly report.

The baseline subsystem trades a fixed $10k virtual book per strategy.
The report needs to answer: *what would the P&L have been at $5k /
$25k / $100k / $500k?*

Linear scaling is the first-order answer (4× capital → 4× P&L). The
honesty layer is **capacity-aware cost adjustment**: the same trade
that's effectively zero-impact at $10k starts paying real market-
impact slippage above ~2% of 5-day ADV. We re-estimate each trade's
costs at the projected qty via the existing `CostModel`.

Inputs:
  trades: list of closed baseline trades for the strategy (P&L already
          realized at sleeve size).
  sleeve: dollar size the trades were executed at (e.g. $10k).
  target_capital: dollar size to project to.
  cost_model: CostModel instance (per-tenant or default).

Output:
  ProjectionRow(capital, projected_pnl, cost_drag_bps, n_trades).

Design notes:
  * `projected_pnl_dollars = sum_trade(pnl × scale_factor - delta_costs)`
    where `delta_costs = costs_at_target_qty - costs_at_sleeve_qty`.
    The trade's *gross* P&L scales linearly; only the *friction* grows
    non-linearly with size.
  * Scale factor = target_capital / sleeve. Applies to each trade's
    realized P&L AND each trade's notional → which feeds CostModel's
    market_impact_bps_per_pct_adv.
  * When a trade has no recorded ADV / spread we fall back to
    CostModel defaults — the result is still directionally honest.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

from app.modules.risk.cost_model import CostModel, CostModelInputs


@dataclass(slots=True, frozen=True)
class ProjectionRow:
    capital: float
    projected_pnl: float
    cost_drag_bps: float
    cost_drag_dollars: float
    n_trades: int
    notes: tuple[str, ...] = field(default_factory=tuple)


@dataclass(slots=True, frozen=True)
class _TradeAdapter:
    """Minimal trade shape the projection needs. Used to keep the
    function agnostic of whether the caller passes BaselineTradeModel
    or a dict."""

    symbol: str
    entry_price: float
    qty: int
    pnl: float
    side: str = "BUY"
    holding_days_estimate: float = 1.0
    spread_bps_p50_5min: float = 4.0
    adv_5d_dollars: float = 50_000_000.0


def _adapt(t: Any) -> _TradeAdapter | None:
    """Coerce a SQL model OR a dict OR anything attribute-shaped into
    a _TradeAdapter. Returns None when the trade lacks fields we need."""
    if t is None:
        return None
    if isinstance(t, dict):
        getter = t.get
    else:
        def getter(key, default=None):
            return getattr(t, key, default)
    symbol = getter("symbol")
    entry_price = getter("entry_price")
    qty = getter("qty")
    pnl = getter("pnl")
    if symbol is None or entry_price is None or qty is None or pnl is None:
        return None
    if float(entry_price) <= 0 or int(qty) <= 0:
        return None
    return _TradeAdapter(
        symbol=str(symbol),
        entry_price=float(entry_price),
        qty=int(qty),
        pnl=float(pnl),
        side=str(getter("side") or "BUY"),
        holding_days_estimate=float(getter("holding_days_estimate") or 1.0),
        spread_bps_p50_5min=float(getter("spread_bps_p50_5min") or 4.0),
        adv_5d_dollars=float(getter("adv_5d_dollars") or 50_000_000.0),
    )


def project_to_capital(
    *,
    trades: Iterable[Any],
    sleeve: float,
    target_capital: float,
    cost_model: CostModel | None = None,
) -> ProjectionRow:
    """Project realized P&L from `sleeve`-sized trades to `target_capital`.

    Linear gross scaling + capacity-aware delta on costs. Returns a
    `ProjectionRow` with `notes` documenting any rows that were
    skipped because they lacked required fields.
    """
    if sleeve <= 0 or target_capital <= 0:
        return ProjectionRow(
            capital=float(target_capital),
            projected_pnl=0.0,
            cost_drag_bps=0.0,
            cost_drag_dollars=0.0,
            n_trades=0,
            notes=("invalid_sleeve_or_target",),
        )
    scale = float(target_capital) / float(sleeve)
    cm = cost_model or CostModel()

    n = 0
    gross_projected_pnl = 0.0
    incremental_costs_dollars = 0.0
    total_notional_projected = 0.0
    skipped = 0
    for raw in trades:
        t = _adapt(raw)
        if t is None:
            skipped += 1
            continue
        n += 1

        # Linear P&L scaling at the projected book.
        gross_projected_pnl += t.pnl * scale

        # Cost delta — recompute costs at sleeve qty AND at target qty,
        # add the difference to the cost-drag bucket. The sleeve qty
        # version is already implicit in `t.pnl` (the realized number).
        sleeve_qty = max(1, int(t.qty))
        target_qty = max(1, int(round(t.qty * scale)))
        sleeve_in = CostModelInputs(
            symbol=t.symbol,
            qty=sleeve_qty,
            entry_price=t.entry_price,
            side=t.side,
            spread_bps_p50_5min=t.spread_bps_p50_5min,
            adv_5d_dollars=t.adv_5d_dollars,
            holding_days_estimate=t.holding_days_estimate,
        )
        target_in = CostModelInputs(
            symbol=t.symbol,
            qty=target_qty,
            entry_price=t.entry_price,
            side=t.side,
            spread_bps_p50_5min=t.spread_bps_p50_5min,
            adv_5d_dollars=t.adv_5d_dollars,
            holding_days_estimate=t.holding_days_estimate,
        )
        sleeve_costs = cm.estimate(sleeve_in)
        target_costs = cm.estimate(target_in)
        incremental_costs_dollars += (
            target_costs.expected_total_cost_dollars
            - sleeve_costs.expected_total_cost_dollars
        )
        total_notional_projected += target_qty * t.entry_price

    projected_pnl = gross_projected_pnl - incremental_costs_dollars
    cost_drag_bps = (
        (incremental_costs_dollars / total_notional_projected) * 10_000.0
        if total_notional_projected > 0
        else 0.0
    )
    notes: tuple[str, ...] = ()
    if skipped > 0:
        notes = (f"skipped_{skipped}_unparseable_rows",)

    return ProjectionRow(
        capital=float(target_capital),
        projected_pnl=round(projected_pnl, 2),
        cost_drag_bps=round(cost_drag_bps, 2),
        cost_drag_dollars=round(incremental_costs_dollars, 2),
        n_trades=n,
        notes=notes,
    )


def project_strategy(
    *,
    trades: list[Any],
    sleeve: float,
    capital_tiers: list[float],
    cost_model: CostModel | None = None,
) -> list[ProjectionRow]:
    """Convenience: project a strategy's trade book to every tier."""
    return [
        project_to_capital(
            trades=trades,
            sleeve=sleeve,
            target_capital=tier,
            cost_model=cost_model,
        )
        for tier in capital_tiers
    ]
