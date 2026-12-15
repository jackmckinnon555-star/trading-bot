"""P.82 — per-symbol liquidity reference for cost estimation.

The CostModel's spread + ADV inputs were flat defaults (4 bps / $50M) for
every symbol, which simultaneously OVERSTATED ultra-liquid ETF friction
(SPY's real median IEX spread is ~1.3 bps) and UNDERSTATED small-cap
friction (LCID measured 13.5 bps). This table anchors the inputs for the
symbols the daily strategies actually trade.

Provenance (honesty requirement — every number is sourced, none tuned):
  * `spread_bps` — median of live IEX top-of-book samples taken
    2026-07-20 ~12:00 ET via the built-in data key (5 samples/symbol),
    rounded conservatively UP to the next 0.5 bps.
  * `adv_dollars` — approximate public 30-day average dollar volume,
    July 2026, rounded conservatively DOWN (order-of-magnitude accuracy
    is all the impact layer needs at this account's trade sizes).

Symbols not listed fall back to the callers' conservative defaults —
absence here never makes a name cheaper.
"""
from __future__ import annotations

# symbol → (median_spread_bps, adv_5d_dollars)
LIQUIDITY_REF: dict[str, tuple[float, float]] = {
    # Broad-index ETFs (measured 2026-07-20: SPY 1.34, QQQ 0.86, IWM 0.68).
    "SPY": (1.5, 30e9),
    "QQQ": (1.0, 15e9),
    "IWM": (1.0, 3e9),
    "DIA": (1.5, 1e9),
    # Mega-caps traded by the momentum/52wk universes (AAPL measured 1.85).
    "AAPL": (2.0, 8e9),
    "MSFT": (2.0, 8e9),
    "NVDA": (2.0, 15e9),
    "AMZN": (2.0, 6e9),
    "GOOGL": (2.0, 4e9),
    "META": (2.0, 5e9),
    "TSLA": (2.0, 15e9),
}

# Conservative fallbacks for unlisted symbols (the pre-P.82 defaults).
DEFAULT_SPREAD_BPS: float = 4.0
DEFAULT_ADV_DOLLARS: float = 50_000_000.0


def spread_bps_for(symbol: str, default: float = DEFAULT_SPREAD_BPS) -> float:
    ref = LIQUIDITY_REF.get((symbol or "").upper())
    return ref[0] if ref else default


def adv_dollars_for(symbol: str, default: float = DEFAULT_ADV_DOLLARS) -> float:
    ref = LIQUIDITY_REF.get((symbol or "").upper())
    return ref[1] if ref else default
