"""P.58 — bracket side-enforcement + price-aware rounding.

Alpaca hard-rejects a bracket whose protective legs sit on the wrong side
of the entry (error 42210000: "stop_loss.stop_price must be <= base_price
- 0.01" / "take_profit.limit_price must be >= base_price + 0.01"). The
production log showed ~50 such rejects/day — every one a trade that never
happened. Two distinct root causes were found:

  1. Sub-$1 names (e.g. PRPL @ $0.4299): the codebase rounds stop/target
     to 2 decimals, so a valid stop of $0.4192 rounds to $0.42 — which is
     ABOVE base-$0.01 ($0.4199) and gets rejected. Fix: round to 4 dp for
     prices under $1.
  2. ≥$1 names (META/NET/AFRM): a strategy/path emitted a `stop_price` at
     or above entry for a BUY (the fixed-qty path forwards raw strategy
     levels without re-derivation). Fix: enforce the levels onto the valid
     side of entry before the order reaches the broker.

`enforce_bracket_sides` is the single guarantee — call it at the broker
choke point. It REPAIRS a wrong-side leg to a sane tier-guardrail default
(so the trade still goes through with sane risk) rather than letting
Alpaca reject it, and reports what it repaired so the upstream bug stays
visible in the logs/audit.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from app.modules.risk.config import GUARDRAILS, classify_price_tier

# Alpaca requires the protective legs be at least this far from the entry.
MIN_MARGIN = 0.01


def round_price(price: float) -> float:
    """Round to a broker-valid precision: 4 dp under $1 (sub-dollar names
    need the extra precision so the rounded value doesn't cross the
    $0.01 margin), else 2 dp."""
    if price is None:
        return price
    p = float(price)
    return round(p, 4) if abs(p) < 1.0 else round(p, 2)


@dataclass(slots=True)
class BracketLevels:
    stop: float
    target: float
    stop_limit: float
    repaired: list[str] = field(default_factory=list)


def enforce_bracket_sides(
    side: str,
    entry: float,
    stop: float | None,
    target: float | None,
    *,
    stop_limit: float | None = None,
    margin: float = MIN_MARGIN,
) -> BracketLevels:
    """Guarantee a bracket's stop/target sit on the valid side of entry.

    BUY  → stop <= entry-margin  AND  target >= entry+margin.
    SELL → stop >= entry+margin  AND  target <= entry-margin.

    A wrong-side (or missing) leg is recomputed from the price-tier
    guardrail distance so the resulting trade keeps a sane risk/reward,
    and its name is recorded in `repaired`. All levels are returned with
    broker-valid rounding + the matching 50 bps stop-limit offset.
    """
    e = float(entry)
    repaired: list[str] = []
    side = (side or "BUY").upper()

    tier = classify_price_tier(e)
    guard = GUARDRAILS.get(tier)
    stop_dist = max(abs(guard.stop_pct) * e if guard else 0.02 * e, margin)
    tgt_dist = max((guard.target_pct * e) if guard else 0.04 * e, margin)

    s = None if stop is None else float(stop)
    t = None if target is None else float(target)

    if side == "BUY":
        if s is None or s > e - margin:
            s = e - stop_dist
            repaired.append("stop")
        if t is None or t < e + margin:
            t = e + tgt_dist
            repaired.append("target")
        stop_limit_out = s * (1.0 - 0.005)
    else:  # SELL / short
        if s is None or s < e + margin:
            s = e + stop_dist
            repaired.append("stop")
        if t is None or t > e - margin:
            t = e - tgt_dist
            repaired.append("target")
        stop_limit_out = s * (1.0 + 0.005)

    # Honor a caller-supplied stop_limit only when the stop wasn't repaired
    # (otherwise it would be stale relative to the new stop).
    if stop_limit is not None and "stop" not in repaired:
        stop_limit_out = float(stop_limit)

    return BracketLevels(
        stop=round_price(s),
        target=round_price(t),
        stop_limit=round_price(stop_limit_out),
        repaired=repaired,
    )
