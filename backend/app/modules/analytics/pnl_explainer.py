"""P.58.D — deterministic per-trade "why it made / lost money" explainer.

Given a closed (or open) trade row plus optional market context, produce a
plain-English narrative + a structured `drivers` breakdown the dashboard
shows when the operator clicks a trade. Keyless and instant — built only
from the trade's own fields + the benchmark (SPY/QQQ) move during the
hold. An optional LLM paragraph (when an Anthropic key is connected) is
layered on top by the API; this module is the always-on source of truth.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass(slots=True)
class PnlExplanation:
    narrative: str
    drivers: dict[str, Any] = field(default_factory=dict)


def _f(v: Any) -> float | None:
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def _money(v: float) -> str:
    sign = "+" if v >= 0 else "−"
    return f"{sign}${abs(v):,.2f}"


def _pct(v: float) -> str:
    sign = "+" if v >= 0 else "−"
    return f"{sign}{abs(v) * 100:.2f}%"


def _hold_phrase(seconds: float | None) -> str:
    if seconds is None or seconds <= 0:
        return ""
    m = seconds / 60.0
    if m < 60:
        return f"{m:.0f} min"
    h = m / 60.0
    if h < 24:
        return f"{h:.1f} h"
    return f"{h / 24.0:.1f} days"


_REASON_PHRASE = {
    "TARGET": "hit its take-profit target",
    "STOP": "was stopped out",
    "MAX_HOLD": "was closed at its max-hold time limit",
    "ORDER_REJECTED": "never filled (the order was rejected)",
    "RECONCILED_EXTERNAL": "was closed externally / reconciled",
    "CLOSE": "was closed",
    "MANUAL": "was closed manually",
}


def explain_trade_pnl(
    trade: Any,
    *,
    spy_move_pct: float | None = None,
    qqq_move_pct: float | None = None,
    entry_thesis: str | None = None,
) -> PnlExplanation:
    """Build the narrative + drivers for one trade.

    `spy_move_pct` / `qqq_move_pct` are the benchmark RETURNS over the
    trade's hold window (e.g. +0.004 = +0.4%); pass None when unavailable.
    `entry_thesis` is the strategy's rationale at entry (from the audit /
    signal) when known.
    """
    side = (getattr(trade, "side", None) or "BUY").upper()
    sym = getattr(trade, "symbol", None) or "the position"
    status = (getattr(trade, "status", None) or "").upper()
    reason = (getattr(trade, "reason", None) or "").upper()
    entry = _f(getattr(trade, "entry_price", None))
    exit_ = _f(getattr(trade, "exit_price", None))
    stop = _f(getattr(trade, "stop_price", None))
    target = _f(getattr(trade, "target_price", None))
    pnl = _f(getattr(trade, "pnl", None))
    pnl_pct = _f(getattr(trade, "pnl_pct", None))
    slip = _f(getattr(trade, "slippage_bps", None))
    regime = getattr(trade, "regime", None) or getattr(trade, "regime_at_entry", None)
    strat = getattr(trade, "strategy_id", None)

    sign = 1.0 if side == "BUY" else -1.0

    drivers: dict[str, Any] = {
        "side": side,
        "won": (pnl is not None and pnl >= 0),
        "reason": reason or None,
        "regime": regime,
        "strategy_id": strat,
    }

    # ── OPEN trade — unrealized framing. ──
    if status == "OPEN" or exit_ is None:
        bits = [f"{sym} is still open ({side})."]
        if entry is not None:
            bits.append(f"Entry was at ${entry:,.4f}." if entry < 1 else f"Entry was at ${entry:,.2f}.")
        if stop is not None and target is not None and entry:
            bits.append(
                f"Risk is framed by a stop at ${stop:,.2f} and a target at "
                f"${target:,.2f}."
            )
        drivers["entry_price"] = entry
        return PnlExplanation(" ".join(bits), drivers)

    # ── CLOSED trade. ──
    move_pct = ((exit_ - entry) / entry * sign) if (entry and entry != 0) else None
    hold_s = None
    et = getattr(trade, "entry_time", None)
    xt = getattr(trade, "exit_time", None)
    if isinstance(et, datetime) and isinstance(xt, datetime):
        try:
            hold_s = (xt - et).total_seconds()
        except Exception:
            hold_s = None

    reason_phrase = _REASON_PHRASE.get(reason, "was closed")

    # 1. Outcome sentence.
    px_fmt = "{:,.4f}" if (entry and entry < 1) else "{:,.2f}"
    parts: list[str] = []
    head = f"{side} {sym} at ${px_fmt.format(entry)} {reason_phrase} at ${px_fmt.format(exit_)}"
    if pnl is not None:
        head += f" — {_money(pnl)}"
        if pnl_pct is not None:
            head += f" ({_pct(pnl_pct)})"
    hold = _hold_phrase(hold_s)
    if hold:
        head += f" after {hold}"
    parts.append(head + ".")

    # 2. Why — price action vs the bracket levels.
    if move_pct is not None:
        won = pnl is not None and pnl >= 0
        if reason == "TARGET":
            parts.append(
                f"The trade worked: price moved {_pct(abs(move_pct))} in your "
                f"favor and reached the target."
            )
        elif reason == "STOP":
            parts.append(
                f"The trade went against you: price moved {_pct(-abs(move_pct))} "
                f"and tripped the protective stop, capping the loss."
            )
        elif reason == "MAX_HOLD":
            parts.append(
                "Neither the target nor the stop was hit — the position was "
                f"closed at its time limit {'up' if won else 'down'} "
                f"{_pct(abs(move_pct))}."
            )
        else:
            parts.append(
                f"Price ended {_pct(move_pct)} from the entry by the time it closed."
            )

    # 3. Market context (benchmark move during the hold).
    if spy_move_pct is not None:
        tail = "tailwind" if (spy_move_pct * sign) > 0 else "headwind"
        parts.append(
            f"The broad market (SPY) was {_pct(spy_move_pct)} over the hold — a "
            f"{tail} for this {side.lower()}."
        )
        drivers["spy_move_pct"] = round(spy_move_pct, 5)
    if qqq_move_pct is not None:
        drivers["qqq_move_pct"] = round(qqq_move_pct, 5)

    # 4. Regime + strategy.
    if regime:
        parts.append(f"Market regime at entry: {regime}.")

    # 5. Entry thesis.
    if entry_thesis:
        parts.append(f"Entry thesis: {entry_thesis}")

    # 6. Slippage / friction.
    if slip is not None and abs(slip) >= 20.0:
        parts.append(f"Execution slippage cost about {abs(slip):.0f} bps.")
        drivers["slippage_bps"] = round(slip, 1)

    drivers.update(
        {
            "entry_price": entry,
            "exit_price": exit_,
            "stop_price": stop,
            "target_price": target,
            "price_move_pct": None if move_pct is None else round(move_pct, 5),
            "pnl": pnl,
            "pnl_pct": pnl_pct,
            "hold_seconds": hold_s,
            "stop_dist_pct": (
                round((entry - stop) / entry * sign, 5)
                if (entry and stop is not None)
                else None
            ),
            "target_dist_pct": (
                round((target - entry) / entry * sign, 5)
                if (entry and target is not None)
                else None
            ),
        }
    )

    return PnlExplanation(" ".join(parts), drivers)
