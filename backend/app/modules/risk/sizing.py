"""RiskSizer — 4-cap composite position sizing.

`RiskSizer.size()` returns the smallest qty across:

  1. Fixed-fractional 1% of equity (default risk_per_trade_pct).
  2. ATR-volatility-adjusted: $-risk = atr_stop_mult * ATR(14).
  3. Kelly-Lite: half-Kelly fraction × equity, only used when historical
     win-rate + avg-win/avg-loss are available (≥100 trades).
  4. Liquidity: qty ≤ 2% of trailing 5-day ADV.
  5. (P.98 A1) Position value: qty ≤ max_position_value / entry — the
     PAPER/LIVE per-position notional cap, sized INSIDE the chain so an
     over-cap signal is TRIMMED instead of rejected at the executor.
  6. (P.98 A1) Exposure headroom: qty ≤ max_additional_notional / entry —
     the notional left under the own-book exposure ratio.

The smallest of the four binds. Always returns the OrderPlan or None when:
  - quote unavailable
  - ATR unavailable
  - resulting qty < 1
  - bracket stop is < $0.01 below entry

Per plan §11.2 risk #2, stop_limit_price is set 50bps below stop_price for
gap-fill protection.
"""
from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal

import structlog

from app.modules.risk.bracket_guard import round_price
from app.modules.risk.config import (
    GUARDRAILS,
    MAX_HOLD_CAP_SECONDS,
    IntradayAtmConfig,
    PriceTier,
    classify_price_tier,
)

log = structlog.get_logger("risk.sizing")


@dataclass(slots=True)
class HistoricalStats:
    """Inputs for the Kelly-Lite cap. Defaults disable Kelly (n=0)."""
    n_trades: int = 0
    win_rate: float = 0.0
    avg_win: float = 0.0
    avg_loss: float = 0.0  # positive number


@dataclass(slots=True)
class OrderPlan:
    symbol: str
    side: Literal["BUY", "SELL"]
    qty: int
    entry_price: float
    stop_price: float
    target_price: float
    stop_limit_price: float
    max_hold_seconds: int
    price_tier: PriceTier
    atr_stop_mult: float
    atr_target_mult: float
    hold_mult: float
    binding_cap: str  # which cap bound (for telemetry)
    # P.98 review2 [C6] — the `ResolvedCostInputs` the orchestrator priced the
    # cost-vs-edge gate with (fresh quote included). Not an order field: the
    # persisted cost snapshot and the submit audit read it, so the record is
    # the measurement the decision used. None when no sizing path set it.
    cost_inputs_resolved: Any = None


@dataclass(slots=True)
class SizerInputs:
    symbol: str
    side: Literal["BUY", "SELL"]
    entry_price: float
    atr14: float
    equity: float
    five_day_adv_shares: float
    history: HistoricalStats
    # ── P.90 — strategy-intent passthrough ──
    # Before P.90 the sizer DISCARDED every strategy's designed horizon
    # (replacing it with the intraday tier guardrail × hold_mult = 90-140
    # minutes) and re-derived stop/target from a 5-MINUTE ATR clipped to
    # intraday tier caps — silently turning multi-day strategies
    # (TURN_OF_MONTH 7d, RSI2 3d, IBS 2d, PAIRS 2-10d, CROSS_ASSET) into
    # ~2-hour scalps with ~1% stops. These fields carry the strategy's
    # own intent through; `apply_tier_guardrails` keeps the tier clamps
    # for INTRADAY strategies only.
    stop_price_override: float | None = None
    target_price_override: float | None = None
    max_hold_seconds_override: int | None = None
    apply_tier_guardrails: bool = True
    # ── P.98 A1 — notional caps INSIDE the min-of-caps chain ──
    # Before P.98 the executor's PAPER/LIVE ceilings were the only notional
    # limit and they REJECTED an over-cap order outright (audit:
    # `position_value:34854>cap:8498`), so the sizer proposed 4-6× the cap
    # and the signal was thrown away. None = inactive (backtests untouched).
    max_position_value: float | None = None       # $ cap on |qty × entry|
    max_additional_notional: float | None = None  # $ headroom under the ratio
    # ── P.98 C — the platform hold ceiling for THIS plan ──
    # None → the flat MAX_HOLD_CAP_SECONDS (pre-P.98 behaviour). The
    # orchestrator passes hold_cap_seconds(timeframe, honor_multi_day=…).
    max_hold_cap_seconds: int | None = None


def fit_under_risk(
    qty: int, stop_distance: float, max_dollar_risk: float | None
) -> int:
    """P.100 C6 — the largest qty' <= qty whose stop-distance risk fits
    under `max_dollar_risk`.

    The fixed-quantity branch applies the sleeve / micro-throttle /
    probation multipliers and the notional caps, but never the LIVE ramp
    percentage — the one control whose entire job is to bound per-trade
    RISK during the first weeks of real money. Shrink-only, and degenerate
    inputs (no cap, unknown stop distance) leave the quantity alone rather
    than guessing.
    """
    if max_dollar_risk is None:
        return int(qty)
    try:
        cap = float(max_dollar_risk)
        dist = float(stop_distance)
    except (TypeError, ValueError):
        return int(qty)
    if math.isnan(cap) or math.isnan(dist) or dist <= 0:
        return int(qty)
    if cap <= 0:
        return 0
    return min(int(qty), int(cap // dist))


def _fit_under_notional(qty: int, price: float, cap: float | None) -> int:
    """P.98 review2 [C0] — the largest qty' <= qty with `qty' x price <= cap`,
    using the executor ceilings' own comparison (`qty * entry > cap`), so a
    sized plan can never be rejected for a notional it was sized under.

    Same None/NaN/<=0 semantics as the notional cap helpers: None or NaN is
    inactive (qty unchanged); a cap of 0 or less leaves no room (0)."""
    if cap is None:
        return int(qty)
    try:
        c = float(cap)
    except (TypeError, ValueError):
        return int(qty)
    if math.isnan(c) or price <= 0:
        return int(qty)
    if c <= 0:
        return 0
    q = min(int(qty), int(math.floor(c / price)))
    while q > 0 and q * price > c:
        q -= 1
    return max(0, q)


class RiskSizer:
    def __init__(
        self,
        *,
        config: IntradayAtmConfig | None = None,
        risk_per_trade_pct: float = 0.01,
        liquidity_pct_of_adv: float = 0.02,
        kelly_fraction: float = 0.5,
        kelly_min_trades: int = 100,
    ):
        self.config = config or IntradayAtmConfig()
        self.risk_per_trade_pct = risk_per_trade_pct
        self.liquidity_pct_of_adv = liquidity_pct_of_adv
        self.kelly_fraction = kelly_fraction
        self.kelly_min_trades = kelly_min_trades

    # ──────────────────────── public API ────────────────────────

    def size(self, inp: SizerInputs) -> OrderPlan | None:
        if inp.entry_price <= 0:
            log.warning("risk.size.bad_entry", symbol=inp.symbol, entry=inp.entry_price)
            return None
        if inp.atr14 <= 0 or math.isnan(inp.atr14):
            log.warning("risk.size.no_atr", symbol=inp.symbol)
            return None
        if inp.equity <= 0:
            return None

        cfg = self.config
        tier = classify_price_tier(inp.entry_price)
        guard = GUARDRAILS[tier]

        # ── Bracket levels ──
        # P.90 — a strategy's own absolute stop/target (its DESIGN) wins
        # when provided. Tier guardrails clamp only INTRADAY strategies
        # (apply_tier_guardrails=True); a multi-day design keeps its wide
        # catastrophe stop, and the risk-based qty math below then sizes
        # AGAINST that wide stop — fewer shares, sane notional.
        guard_stop, guard_target = self._guardrail_levels(
            inp.entry_price, inp.side, guard
        )
        if (
            inp.stop_price_override is not None
            and inp.target_price_override is not None
        ):
            stop_price = float(inp.stop_price_override)
            target_price = float(inp.target_price_override)
            if inp.apply_tier_guardrails:
                stop_price = self._tighter_stop(inp.side, stop_price, guard_stop)
                target_price = self._tighter_target(
                    inp.side, target_price, guard_target
                )
        else:
            per_share_atr_risk = cfg.atr_stop_mult * inp.atr14
            per_share_atr_reward = cfg.atr_target_mult * inp.atr14

            if inp.side == "BUY":
                atr_stop = inp.entry_price - per_share_atr_risk
                atr_target = inp.entry_price + per_share_atr_reward
            else:
                atr_stop = inp.entry_price + per_share_atr_risk
                atr_target = inp.entry_price - per_share_atr_reward

            # Combine ATR vs hard tier guardrail (use the TIGHTER of the two
            # to ensure we never exceed the per-tier hard cap).
            stop_price = self._tighter_stop(inp.side, atr_stop, guard_stop)
            target_price = self._tighter_target(inp.side, atr_target, guard_target)

        # Side-validity: an override on the wrong side of entry is a
        # broken design — refuse rather than submit a reject-able bracket.
        if inp.side == "BUY" and not (stop_price < inp.entry_price < target_price):
            log.warning(
                "risk.size.levels_wrong_side",
                symbol=inp.symbol,
                entry=inp.entry_price,
                stop=stop_price,
                target=target_price,
            )
            return None
        if inp.side == "SELL" and not (target_price < inp.entry_price < stop_price):
            log.warning(
                "risk.size.levels_wrong_side",
                symbol=inp.symbol,
                entry=inp.entry_price,
                stop=stop_price,
                target=target_price,
            )
            return None

        # Bracket sanity: stop must be ≥ $0.01 from entry.
        per_share_risk = abs(inp.entry_price - stop_price)
        if per_share_risk < 0.01:
            log.warning(
                "risk.size.stop_too_close",
                symbol=inp.symbol,
                entry=inp.entry_price,
                stop=stop_price,
            )
            return None

        # ── 4-cap composite ──
        cap_frac = self._cap_fixed_fractional(inp.equity, per_share_risk)
        cap_atr = self._cap_atr_vol(inp.equity, per_share_risk)
        cap_kelly = self._cap_kelly(inp.equity, per_share_risk, inp.history)
        cap_liq = self._cap_liquidity(inp.five_day_adv_shares)
        # P.98 A1 — notional caps (None when the caller didn't supply one).
        # P.98 review2 [C0] — priced at the entry the PLAN carries
        # (`round_price`), which is the price both executor ceilings multiply
        # the qty by. Dividing by the raw proposal price sized an order that
        # rounded UP over the cap ($2.645 -> $2.65: 3780 shares = $10,017)
        # and the executor rejected it; A1's contract is trim, never reject.
        plan_entry = round_price(inp.entry_price)
        if not plan_entry or plan_entry <= 0:
            plan_entry = inp.entry_price
        cap_pos = self._cap_position_value(plan_entry, inp.max_position_value)
        cap_head = self._cap_exposure_headroom(
            plan_entry, inp.max_additional_notional
        )

        candidates = {
            "fixed_fractional": cap_frac,
            "atr_vol": cap_atr,
            "kelly": cap_kelly,
            "liquidity": cap_liq,
            "position_value": cap_pos,
            "exposure_headroom": cap_head,
        }
        # Drop None caps (e.g. Kelly when history insufficient).
        active = {k: v for k, v in candidates.items() if v is not None}
        if not active:
            return None
        binding_cap, qty = min(active.items(), key=lambda kv: kv[1])
        qty = math.floor(qty)
        # [C0] floor(cap / price) can still leave `qty x price` a hair over a
        # cap in float arithmetic: trim with the executor's own comparison.
        for _cap_name, _cap_val in (
            ("position_value", inp.max_position_value),
            ("exposure_headroom", inp.max_additional_notional),
        ):
            _fitted = _fit_under_notional(qty, plan_entry, _cap_val)
            if _fitted < qty:
                qty = _fitted
                binding_cap = _cap_name
        if qty < 1:
            log.info(
                "risk.size.qty_zero",
                symbol=inp.symbol,
                caps=active,
                entry=inp.entry_price,
            )
            return None

        # 50 bps below stop for stop-limit (long) / above for short.
        # P.58 — price-aware rounding: 4 dp under $1 so a sub-dollar stop
        # doesn't round across Alpaca's $0.01 margin (the PRPL reject).
        stop_limit_price = round_price(
            stop_price * (1.0 - 0.005)
            if inp.side == "BUY"
            else stop_price * (1.0 + 0.005)
        )

        # ── Holding horizon ──
        # P.90 — the strategy's designed max_hold governs when provided
        # (it used to be silently REPLACED by the intraday tier default,
        # truncating every multi-day strategy to 90-140 minutes). The
        # platform-wide MAX_HOLD_CAP_SECONDS (~5 trading days, operator
        # decision) is the only ceiling; strategies without a hint keep
        # the legacy tier default.
        if (
            inp.max_hold_seconds_override is not None
            and inp.max_hold_seconds_override > 0
        ):
            max_hold = int(inp.max_hold_seconds_override)
        else:
            max_hold = int(guard.max_hold_seconds * cfg.hold_mult)
        # P.98 C — the platform ceiling is per-plan now: MULTI_DAY plans get
        # the 35-day cap when the operator's toggle is ON (the orchestrator
        # resolves it via risk.config.hold_cap_seconds); everything else —
        # and every caller that passes None — keeps the flat 7-day cap.
        _cap = (
            int(inp.max_hold_cap_seconds)
            if inp.max_hold_cap_seconds is not None and inp.max_hold_cap_seconds > 0
            else MAX_HOLD_CAP_SECONDS
        )
        max_hold = min(max_hold, _cap)

        return OrderPlan(
            symbol=inp.symbol,
            side=inp.side,
            qty=qty,
            entry_price=plan_entry,
            stop_price=round_price(stop_price),
            target_price=round_price(target_price),
            stop_limit_price=stop_limit_price,
            max_hold_seconds=max_hold,
            price_tier=tier,
            atr_stop_mult=cfg.atr_stop_mult,
            atr_target_mult=cfg.atr_target_mult,
            hold_mult=cfg.hold_mult,
            binding_cap=binding_cap,
        )

    # ──────────────────────── caps ────────────────────────

    def _cap_fixed_fractional(
        self, equity: float, per_share_risk: float
    ) -> float | None:
        risk_dollars = self.risk_per_trade_pct * equity
        if per_share_risk <= 0:
            return None
        return risk_dollars / per_share_risk

    def _cap_atr_vol(self, equity: float, per_share_risk: float) -> float | None:
        # ATR-vol-adjusted is mathematically the same form as fixed-fractional
        # given that per_share_risk already encodes ATR scaling. We surface it
        # as a separate cap so we can vary the dollar budget when volatility
        # is elevated. For the MVP this matches fixed-fractional (no scaling).
        return self._cap_fixed_fractional(equity, per_share_risk)

    def _cap_kelly(
        self,
        equity: float,
        per_share_risk: float,
        h: HistoricalStats,
    ) -> float | None:
        if h.n_trades < self.kelly_min_trades:
            return None
        if h.avg_loss <= 0 or h.avg_win <= 0:
            return None
        # Kelly fraction f* = W − (1 − W)/R, where R = avg_win/avg_loss.
        R = h.avg_win / h.avg_loss
        f_star = h.win_rate - (1.0 - h.win_rate) / R
        if f_star <= 0:
            return 0.0  # avoid trading on negative-edge bucket
        f_used = self.kelly_fraction * f_star
        risk_dollars = f_used * equity
        return risk_dollars / per_share_risk

    def _cap_liquidity(self, five_day_adv_shares: float) -> float | None:
        if five_day_adv_shares <= 0:
            return None
        return self.liquidity_pct_of_adv * five_day_adv_shares

    # ── P.98 A1 — notional caps ──

    @staticmethod
    def _cap_position_value(
        entry_price: float, max_position_value: float | None
    ) -> float | None:
        """qty ≤ max_position_value / entry. None cap → inactive; a cap of
        0 or less binds at 0 (the caller has no room for this name)."""
        if max_position_value is None:
            return None
        try:
            cap = float(max_position_value)
        except (TypeError, ValueError):
            return None
        if math.isnan(cap):
            return None
        if cap <= 0 or entry_price <= 0:
            return 0.0
        return cap / entry_price

    @staticmethod
    def _cap_exposure_headroom(
        entry_price: float, max_additional_notional: float | None
    ) -> float | None:
        """qty ≤ remaining notional headroom / entry. Same None/0 semantics
        as `_cap_position_value` — exhausted headroom sizes to nothing."""
        if max_additional_notional is None:
            return None
        try:
            head = float(max_additional_notional)
        except (TypeError, ValueError):
            return None
        if math.isnan(head):
            return None
        if head <= 0 or entry_price <= 0:
            return 0.0
        return head / entry_price

    # ──────────────────────── guardrails ────────────────────────

    @staticmethod
    def _guardrail_levels(
        entry: float, side: str, guard
    ) -> tuple[float, float]:
        if side == "BUY":
            return entry * (1 + guard.stop_pct), entry * (1 + guard.target_pct)
        return entry * (1 - guard.stop_pct), entry * (1 - guard.target_pct)

    @staticmethod
    def _tighter_stop(side: str, atr_stop: float, guard_stop: float) -> float:
        # For long: tighter stop is the HIGHER of the two (closer to entry).
        # For short: tighter stop is the LOWER (closer to entry).
        if side == "BUY":
            return max(atr_stop, guard_stop)
        return min(atr_stop, guard_stop)

    @staticmethod
    def _tighter_target(side: str, atr_target: float, guard_target: float) -> float:
        if side == "BUY":
            return min(atr_target, guard_target)
        return max(atr_target, guard_target)


def avg_daily_volume(closes: Iterable[float], volumes: Iterable[float], days: int = 5) -> float:
    """Helper for callers to compute 5-day ADV in shares."""
    vols = list(volumes)
    if len(vols) < days:
        return 0.0
    return sum(vols[-days:]) / days
