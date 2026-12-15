"""Bar replay — two modes.

## Mode A — `replay_with_bars` (preferred, real)

Walks the actual intra-trade bar series from `BarSource` (Alpaca historical)
under the candidate combo's stop / target / max_hold rules. Calls
`replay_against_bars` from the optimizer's evaluator so the simulator and
optimizer use IDENTICAL exit-rule semantics.

## Mode B — `replay_synthetic` (fallback)

Uses the simplified realized_high/realized_low/realized_close approach.
Kept for unit tests and for users without Alpaca historical access.

Per pivot plan §P.A.2.
"""
from __future__ import annotations

import math
import random
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime

from app.modules.optimizer.evaluator import (
    TradeWithBars,
    replay_against_bars,
)
from app.modules.optimizer.grid import AtrCombo
from app.modules.simulator.config import SimConfig
from app.modules.simulator.results import TradeOutcome


@dataclass(slots=True)
class HistoricalTrade:
    ts: str
    symbol: str
    side: str
    entry_price: float
    realized_high: float
    realized_low: float
    realized_close: float
    realized_pnl: float
    realized_minutes: int
    entry_atr: float = 0.0   # populated when bars are available


# ─────────────────────────── Mode A — real bars ───────────────────────────


async def replay_with_bars(
    history: list[HistoricalTrade],
    cfg: SimConfig,
    *,
    bar_source,
    base_max_hold_seconds: int = 60 * 60,
) -> list[TradeOutcome]:
    """Replay each historical trade against real bars under cfg's exit rules."""
    combo = AtrCombo(
        atr_stop_mult=cfg.atr_stop_mult,
        atr_target_mult=cfg.atr_target_mult,
        hold_mult=cfg.hold_mult,
    )
    out: list[TradeOutcome] = []
    for h in history:
        try:
            entry_ts = datetime.fromisoformat(h.ts.replace("Z", "+00:00"))
        except Exception:
            entry_ts = datetime.now(UTC)

        bars = await bar_source.bars_for_trade(
            h.symbol, entry_ts, max_minutes=base_max_hold_seconds // 60 + 60
        )
        if not bars:
            # No bars cached and no broker: produce a zero-pnl row marked as such.
            out.append(
                TradeOutcome(
                    ts=h.ts,
                    symbol=h.symbol,
                    side=h.side,
                    entry_price=h.entry_price,
                    exit_price=h.entry_price,
                    qty=1,
                    pnl=0.0,
                    reason="NO_BAR_DATA",
                )
            )
            continue

        # ATR proxy when entry_atr is missing: half the realized range from bars.
        atr = h.entry_atr
        if atr <= 0:
            highs = [b.high for b in bars[:14]]
            lows = [b.low for b in bars[:14]]
            atr = max(0.01, (max(highs) - min(lows)) / 2.0) if highs else 0.01

        twb = TradeWithBars(
            symbol=h.symbol,
            side=h.side,
            entry_price=h.entry_price,
            entry_atr=atr,
            bars=bars,
            realized_pnl=h.realized_pnl,
        )
        pnl_per_share, reason = replay_against_bars(
            combo, twb, base_max_hold_seconds=base_max_hold_seconds
        )
        # Slippage cost per share (one-way, conservative).
        pnl_per_share -= h.entry_price * (cfg.slippage_bps / 10_000)

        out.append(
            TradeOutcome(
                ts=h.ts,
                symbol=h.symbol,
                side=h.side,
                entry_price=h.entry_price,
                exit_price=(
                    h.entry_price + pnl_per_share
                    if h.side == "BUY"
                    else h.entry_price - pnl_per_share
                ),
                qty=1,
                pnl=pnl_per_share,
                reason=reason,
            )
        )
    return out


# ─────────────────────────── Mode B — synthetic fallback ──────────────────


def _adjust_pnl(
    h: HistoricalTrade,
    cfg: SimConfig,
    *,
    rng: random.Random,
) -> tuple[float, str]:
    entry = h.entry_price
    if entry <= 0:
        return 0.0, "BAD_INPUT"
    atr_proxy = max(0.01, (h.realized_high - h.realized_low) / 2.0)

    if h.side == "BUY":
        stop = entry - cfg.atr_stop_mult * atr_proxy
        target = entry + cfg.atr_target_mult * atr_proxy
        if h.realized_low <= stop:
            return stop - entry, "STOP_ATR"
        if h.realized_high >= target:
            return target - entry, "TARGET_HIT"
    else:
        stop = entry + cfg.atr_stop_mult * atr_proxy
        target = entry - cfg.atr_target_mult * atr_proxy
        if h.realized_high >= stop:
            return entry - stop, "STOP_ATR"
        if h.realized_low <= target:
            return entry - target, "TARGET_HIT"

    drift = h.realized_close - entry
    if h.side == "SELL":
        drift = -drift
    drift *= math.sqrt(max(0.5, cfg.hold_mult))
    drift -= entry * (cfg.slippage_bps / 10_000)
    drift += rng.gauss(0, atr_proxy * 0.05)
    return drift, "TIME_MAX_HOLD"


def replay_synthetic(
    history: Iterable[HistoricalTrade],
    cfg: SimConfig,
    *,
    rng: random.Random | None = None,
) -> list[TradeOutcome]:
    rng = rng or random.Random(cfg.seed)
    out: list[TradeOutcome] = []
    for h in history:
        pnl, reason = _adjust_pnl(h, cfg, rng=rng)
        out.append(
            TradeOutcome(
                ts=h.ts,
                symbol=h.symbol,
                side=h.side,
                entry_price=h.entry_price,
                exit_price=(
                    h.entry_price + pnl
                    if h.side == "BUY"
                    else h.entry_price - pnl
                ),
                qty=1,
                pnl=pnl,
                reason=reason,
            )
        )
    return out


# Back-compat alias — old code calls `replay()` which used the synthetic path.
replay = replay_synthetic
