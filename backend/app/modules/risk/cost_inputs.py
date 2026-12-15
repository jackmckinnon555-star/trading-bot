"""P.98 B1 — resolve the CostModel's per-trade market inputs from real data.

"Fix the ruler": before P.98 the orchestrator fed the live cost model two
constants — `spread_bps_p50_5min=4.0` for every symbol, and an ADV faked
as `five_day_adv * entry_price` where `five_day_adv` silently defaulted
to 1,000,000 SHARES whenever the 5-minute ring held fewer than 5 days of
bars. An unknown $100 name therefore looked like $100M/day of dollar
volume and earned the >= $100M "liquid" floor discount in cost_model.py
purely because we had NOT measured it.

This module is the single place that turns whatever we actually have —
a live top-of-book quote, the P.82 per-symbol reference table, the
symbol's own 5-minute ring — into the two numbers `CostModelInputs`
needs, and labels where each number came from so the cost-honest
snapshot can record it.

Resolution order (first usable source wins; every source is guarded so
nan / non-positive / raising inputs fall through to the next):

  spread_bps   quote  (fresh AND two-sided AND spread > 0)
               -> liquidity_ref.spread_bps_for  (listed symbols only)
               -> DEFAULT_SPREAD_BPS
  adv_dollars  liquidity_ref.adv_dollars_for    (listed symbols only)
               -> ring (>= MIN_RING_DAYS_FOR_ADV full days of volume)
               -> DEFAULT_ADV_DOLLARS

P.82 rule, restated: absence of data never makes a name CHEAPER. The
default ADV sits below the $100M liquid tier so an unmeasured symbol
pays the full slippage floor, and a stale / one-sided quote can never
undercut the reference table's measured spread for a listed symbol
(the quote is simply discarded and the table answers).

Pure and synchronous: no I/O, no orchestrator imports. The caller
fetches the quote (`MarketDataAggregator.quote`) and the ring lists
(`ring.volumes("5Min")` / `ring.closes("5Min")`) and passes them in.
"""
from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from app.modules.risk.liquidity_ref import adv_dollars_for, spread_bps_for

# The pre-P.98 constant, kept as the last resort (same value as
# liquidity_ref.DEFAULT_SPREAD_BPS; pinned equal by the unit tests).
DEFAULT_SPREAD_BPS: float = 4.0
# Conservative: below cost_model.LIQUID_ADV_DOLLARS (1e8), so an
# unmeasured symbol pays the full base+latency floor (scale 1.0) instead
# of the 0.6x liquid-tier discount the faked 1,000,000-share ADV used to
# unlock for any name priced >= $100.
DEFAULT_ADV_DOLLARS: float = 50_000_000.0
MIN_RING_DAYS_FOR_ADV: int = 5
BARS_PER_DAY_5MIN: int = 78  # 6.5h RTH / 5 min

SPREAD_SOURCE_QUOTE = "quote"
SPREAD_SOURCE_REF = "liquidity_ref"
ADV_SOURCE_REF = "liquidity_ref"
ADV_SOURCE_RING = "ring"
SOURCE_DEFAULT = "default"


@dataclass(slots=True, frozen=True)
class ResolvedCostInputs:
    spread_bps: float
    spread_source: str   # "quote" | "liquidity_ref" | "default"
    adv_dollars: float
    adv_source: str      # "liquidity_ref" | "ring" | "default"


def resolve_cost_inputs(
    symbol: str,
    *,
    entry_price: float,
    quote: Any = None,
    ring_volumes: Sequence[float] | None = None,
    ring_closes: Sequence[float] | None = None,
    bars_per_day: int = BARS_PER_DAY_5MIN,
) -> ResolvedCostInputs:
    """Resolve (spread_bps, adv_dollars) for `symbol` from the best
    available source, labelling each. Never raises.

    `quote` is duck-typed against `market_data.models.Quote`: it is
    accepted only when `two_sided` is truthy (or, if that flag is
    absent, both `bid` and `ask` are > 0), `is_fresh()` is truthy (a
    missing `is_fresh` counts as fresh — the caller just fetched it),
    and `spread_bps` is a finite number > 0.

    `ring_volumes` / `ring_closes` are the symbol's 5-minute ring
    (oldest first). The ring is used for ADV only when it holds at
    least `MIN_RING_DAYS_FOR_ADV * bars_per_day` bars; the last day's
    mean close prices the shares when `ring_closes` is given, else
    `entry_price`.
    """
    spread_bps, spread_source = _resolve_spread(symbol, quote)
    adv_dollars, adv_source = _resolve_adv(
        symbol, entry_price, ring_volumes, ring_closes, bars_per_day
    )
    return ResolvedCostInputs(
        spread_bps=spread_bps,
        spread_source=spread_source,
        adv_dollars=adv_dollars,
        adv_source=adv_source,
    )


# ────────────────────────── helpers ──────────────────────────


def _positive_finite(value: Any) -> float | None:
    """The value when it is a finite REAL number > 0, else None.

    P.98 — the type check is load-bearing, not defensive noise: `float()`
    coerces `True` and a bare `MagicMock()` to 1.0, which would fabricate a
    1-bp spread (or a $1 ADV) out of a non-measurement and hand the name the
    cheapest cost tier. Absence must never make a name cheaper (the P.82
    rule), so anything that is not genuinely a number reads as "no
    measurement" and falls through to the next source.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    v = float(value)
    if not math.isfinite(v) or v <= 0.0:
        return None
    return v


def _read(obj: Any, name: str, default: Any = None) -> Any:
    """Attribute-or-zero-arg-method read. The real `Quote` exposes
    `spread_bps` / `two_sided` as properties and `is_fresh` as a method;
    duck-typed doubles may use plain attributes for any of them."""
    v = getattr(obj, name, default)
    return v() if callable(v) else v


def _quote_spread(quote: Any) -> float | None:
    """The quote's spread when it is usable as a measurement, else None."""
    if quote is None:
        return None
    two_sided = _read(quote, "two_sided", None)
    if two_sided is None:
        # Duck-typed quote without the P.71 flag: derive it the same way
        # `Quote.two_sided` does. Missing bid/ask -> not two-sided.
        two_sided = (
            _positive_finite(getattr(quote, "bid", None)) is not None
            and _positive_finite(getattr(quote, "ask", None)) is not None
        )
    if not two_sided:
        return None
    if not _read(quote, "is_fresh", True):
        return None
    return _positive_finite(_read(quote, "spread_bps", None))


def _resolve_spread(symbol: str, quote: Any) -> tuple[float, str]:
    try:
        measured = _quote_spread(quote)
    except Exception:
        measured = None
    if measured is not None:
        return measured, SPREAD_SOURCE_QUOTE
    # `spread_bps_for` returns `default` for unlisted symbols; a nan
    # sentinel lets `_positive_finite` reject it without a second lookup.
    try:
        ref = _positive_finite(spread_bps_for(symbol, default=math.nan))
    except Exception:
        ref = None
    if ref is not None:
        return ref, SPREAD_SOURCE_REF
    return DEFAULT_SPREAD_BPS, SOURCE_DEFAULT


def _ring_adv_dollars(
    entry_price: Any,
    ring_volumes: Sequence[float] | None,
    ring_closes: Sequence[float] | None,
    bars_per_day: Any,
) -> float | None:
    """5-day average dollar volume from the ring, or None when the ring
    is too short / corrupt / unpriceable."""
    if not ring_volumes:
        return None
    bpd = int(bars_per_day)
    if bpd <= 0:
        # Guard the `seq[-0:]` trap: a zero window would return the
        # WHOLE ring and pass the length check trivially.
        return None
    window = MIN_RING_DAYS_FOR_ADV * bpd
    vols = list(ring_volumes)
    if len(vols) < window:
        return None
    total = 0.0
    for v in vols[-window:]:
        fv = float(v)
        if not math.isfinite(fv) or fv < 0.0:
            return None  # corrupt window — don't pretend we measured it
        total += fv
    adv_shares = _positive_finite(total / MIN_RING_DAYS_FOR_ADV)
    if adv_shares is None:
        return None
    price: float | None = None
    if ring_closes:
        last_day = [
            c
            for c in (_positive_finite(x) for x in list(ring_closes)[-bpd:])
            if c is not None
        ]
        if last_day:
            price = sum(last_day) / len(last_day)
    if price is None:
        price = _positive_finite(entry_price)
    if price is None:
        return None
    return _positive_finite(adv_shares * price)


def _resolve_adv(
    symbol: str,
    entry_price: Any,
    ring_volumes: Sequence[float] | None,
    ring_closes: Sequence[float] | None,
    bars_per_day: Any,
) -> tuple[float, str]:
    try:
        ref = _positive_finite(adv_dollars_for(symbol, default=math.nan))
    except Exception:
        ref = None
    if ref is not None:
        return ref, ADV_SOURCE_REF
    try:
        ring = _ring_adv_dollars(entry_price, ring_volumes, ring_closes, bars_per_day)
    except Exception:
        ring = None
    if ring is not None:
        return ring, ADV_SOURCE_RING
    return DEFAULT_ADV_DOLLARS, SOURCE_DEFAULT
