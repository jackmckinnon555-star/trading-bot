"""Per-combo fitness evaluator with two replay modes.

## Composite fitness (unchanged)

  + 0.40 * sharpe_term         # Sharpe / 2 clipped to [0, 1]
  + 0.25 * pf_term             # min(profit_factor, 2.0) / 2.0
  + 0.20 * win_rate_term       # win_rate (0..1)
  - 0.15 * drawdown_term       # |max_dd| / 0.20 clipped to [0, 1]

## Replay modes

### Mode A — `replay_against_bars` (correct, preferred)

Bar-by-bar simulation: walks the realized intra-trade bar series under the
candidate combo's stop / target / max_hold rules. First trigger wins. This
is the version that actually answers "how would this combo have done on
this trade" honestly. Used by the simulator when bars are available
(P.A.2 wires this up via the Alpaca historical bar cache).

### Mode B — `replay_trade_pnls` (approximate, fallback)

Scales realized PnL by ratios. Cheap; useful for unit tests and for the
optimizer when bar data isn't loaded yet. Documented as approximate —
absolute fitness numbers are NOT trustworthy in this mode, but RELATIVE
fitness across combos remains meaningful (the same scaling is applied to
every combo, so neighbor robustness is preserved).

Per pivot plan §P.A: Mode A is the truth-source for absolute fitness;
Mode B is a fallback only.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from app.modules.optimizer.grid import AtrCombo

# ─────────────────────────── Result types ───────────────────────────


@dataclass(slots=True)
class FitnessResult:
    sharpe: float
    profit_factor: float
    win_rate: float
    max_dd: float
    trade_count: int
    fitness: float
    pnls: list[float]


@dataclass(slots=True)
class IntradayBar:
    """Minimal bar shape for replay — open/high/low/close/ts."""
    ts_offset_seconds: int   # offset from trade entry; entry bar = 0
    open: float
    high: float
    low: float
    close: float


@dataclass(slots=True)
class TradeWithBars:
    """Single historical trade with the intra-trade bar series.

    `bars` MUST be in chronological order with entry bar at index 0.
    `entry_atr` is the ATR(14) value at entry, used to compute candidate
    stop/target offsets.
    """
    symbol: str
    side: str                                # "BUY" or "SELL"
    entry_price: float
    entry_atr: float
    bars: list[IntradayBar] = field(default_factory=list)
    realized_pnl: float = 0.0                # for fallback / sanity check


# ─────────────────────────── Stats helpers ───────────────────────────


def _sharpe(pnls: list[float]) -> float:
    if len(pnls) < 5:
        return 0.0
    m = sum(pnls) / len(pnls)
    var = sum((x - m) ** 2 for x in pnls) / max(1, len(pnls) - 1)
    if var <= 0:
        return 0.0
    return m / math.sqrt(var)


def _profit_factor(pnls: list[float]) -> float:
    wins = sum(p for p in pnls if p > 0)
    losses = abs(sum(p for p in pnls if p < 0))
    if losses <= 0:
        return float("inf") if wins > 0 else 0.0
    return wins / losses


def _max_drawdown(pnls: list[float]) -> float:
    cum = 0.0
    peak = 0.0
    max_dd = 0.0
    for p in pnls:
        cum += p
        peak = max(peak, cum)
        dd = cum - peak
        max_dd = min(max_dd, dd)
    return abs(max_dd)


def evaluate(
    combo: AtrCombo,
    pnls: list[float],
    *,
    starting_equity: float = 100_000.0,
) -> FitnessResult:
    if not pnls:
        return FitnessResult(0, 0, 0, 0, 0, 0.0, pnls=[])
    sharpe = _sharpe(pnls)
    pf = _profit_factor(pnls)
    wins = sum(1 for p in pnls if p > 0)
    win_rate = wins / len(pnls)
    max_dd = _max_drawdown(pnls)
    max_dd_pct = max_dd / starting_equity if starting_equity > 0 else 0.0

    sharpe_term = max(0.0, min(1.0, sharpe / 2.0))
    pf_term = min(2.0, pf if pf < float("inf") else 2.0) / 2.0
    win_term = win_rate
    dd_term = min(1.0, max_dd_pct / 0.20)

    fitness = (
        0.40 * sharpe_term
        + 0.25 * pf_term
        + 0.20 * win_term
        - 0.15 * dd_term
    )
    return FitnessResult(
        sharpe=sharpe,
        profit_factor=pf,
        win_rate=win_rate,
        max_dd=max_dd,
        trade_count=len(pnls),
        fitness=fitness,
        pnls=list(pnls),
    )


# ─────────────────────────── Mode A — bar replay ───────────────────────────


def replay_against_bars(
    combo: AtrCombo,
    trade: TradeWithBars,
    *,
    base_max_hold_seconds: int = 60 * 60,
) -> tuple[float, str]:
    """Bar-by-bar replay of a single trade under `combo`.

    Returns (pnl_per_share, reason). `reason` ∈ {STOP_ATR, TARGET_HIT,
    TIME_MAX_HOLD, BAD_INPUT}.

    For each bar after entry:
      - If side BUY: stop hit when bar.low <= entry - combo.atr_stop_mult * atr;
        target hit when bar.high >= entry + combo.atr_target_mult * atr.
      - If side SELL: mirror.
      - If both stop and target are inside the same bar's range, conservatively
        assume STOP fires first (worst-case).
      - Time exit at combo.hold_mult * base_max_hold_seconds: exit at that bar's close.
    """
    if trade.entry_atr <= 0 or trade.entry_price <= 0 or not trade.bars:
        return 0.0, "BAD_INPUT"

    stop_offset = combo.atr_stop_mult * trade.entry_atr
    target_offset = combo.atr_target_mult * trade.entry_atr
    max_hold_s = int(combo.hold_mult * base_max_hold_seconds)

    if trade.side == "BUY":
        stop_price = trade.entry_price - stop_offset
        target_price = trade.entry_price + target_offset
        sign = 1.0
    else:
        stop_price = trade.entry_price + stop_offset
        target_price = trade.entry_price - target_offset
        sign = -1.0

    # Stop must be at least $0.01 from entry (Alpaca bracket constraint).
    if abs(trade.entry_price - stop_price) < 0.01:
        return 0.0, "BAD_INPUT"

    for bar in trade.bars:
        # Time exit
        if bar.ts_offset_seconds >= max_hold_s:
            return sign * (bar.close - trade.entry_price), "TIME_MAX_HOLD"

        if trade.side == "BUY":
            stop_hit = bar.low <= stop_price
            target_hit = bar.high >= target_price
        else:
            stop_hit = bar.high >= stop_price
            target_hit = bar.low <= target_price

        if stop_hit and target_hit:
            # Conservative: stop fires first (worst-case for trader).
            return sign * (stop_price - trade.entry_price), "STOP_ATR"
        if stop_hit:
            return sign * (stop_price - trade.entry_price), "STOP_ATR"
        if target_hit:
            return sign * (target_price - trade.entry_price), "TARGET_HIT"

    # Series ended without trigger — exit at last bar's close (force EOD).
    last = trade.bars[-1]
    return sign * (last.close - trade.entry_price), "TIME_FORCED_EOD"


def replay_against_bars_batch(
    combo: AtrCombo,
    trades: list[TradeWithBars],
    *,
    base_max_hold_seconds: int = 60 * 60,
) -> list[float]:
    """Per-share PnLs under `combo`; one entry per trade."""
    out: list[float] = []
    for t in trades:
        pnl_per_share, _reason = replay_against_bars(
            combo, t, base_max_hold_seconds=base_max_hold_seconds
        )
        out.append(pnl_per_share)
    return out


# ─────────────────────────── Mode B — fallback ───────────────────────────


def replay_trade_pnls(
    combo: AtrCombo,
    history: list[float],          # realized per-trade pnls under prior config
    *,
    prior_combo: AtrCombo | None = None,
) -> list[float]:
    """APPROXIMATE PnL replay by R:R scaling.

    Used when bar data isn't available (early bootstrap, unit tests).
    Absolute numbers from this function are NOT trustworthy. Relative
    comparison across combos IS meaningful because the same scaling
    transformation applies to every combo.
    """
    if prior_combo is None:
        return list(history)
    if prior_combo.atr_target_mult <= 0 or prior_combo.atr_stop_mult <= 0:
        return list(history)

    out: list[float] = []
    for p in history:
        if p > 0:
            out.append(p * (combo.atr_target_mult / max(0.01, prior_combo.atr_target_mult)))
        else:
            out.append(p * (combo.atr_stop_mult / max(0.01, prior_combo.atr_stop_mult)))
    # Hold-mult scaling: longer holds typically reduce edge per random walk
    # variance — sqrt-scale by ratio of prior to new hold.
    if combo.hold_mult > 0:
        hold_factor = math.sqrt(prior_combo.hold_mult / max(0.5, combo.hold_mult))
        out = [p * hold_factor for p in out]
    return out
