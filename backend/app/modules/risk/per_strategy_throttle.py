"""PerStrategyThrottle — P.63.D.

The global DrawdownThrottle + DailyLossBreaker protect the whole book, but
nothing de-risks a SINGLE strategy that's having a bad week while the rest of
the book is fine. This lightweight, per-strategy rolling-drawdown micro-throttle
closes that gap.

When a scored strategy's recent realized cumulative-PnL drawdown crosses a
threshold (≥15% PAPER/LIVE, ≥20% DEMO), its sizing is cut to 75% via a
*dedicated* `micro_throttle_mult` lever — NOT by writing `sleeve_pct` (which the
global throttle / SleeveAllocator / LifecycleManager already own; a second
writer there would clobber them). The orchestrator sizer multiplies this lever
in alongside the P.61.6 sleeve ratio, so the offending strategy de-risks
without being stopped or touching the global controls. It restores to full size
when the drawdown recovers below ~10%.

This NEVER kills a strategy and never engages the kill switch — it only scales
position size down a notch and back up. State is in-memory: after a
soft_restart the new strategy instances default to `micro_throttle_mult=1.0`
and the next 6h evaluation re-applies the cut if the strategy is still in
drawdown (fail-safe-open by a single eval cycle — acceptable for a de-risk).
"""
from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any

from app.modules.risk.drawdown_throttle import compute_drawdown_equity

log = logging.getLogger(__name__)

# Default rolling window (most-recent N closed trades) used as the "recent bad
# week" proxy — the conviction evaluator's per-strategy pnl series carries no
# timestamps, so a trade-count window stands in for a calendar window.
DEFAULT_WINDOW = 40
DEFAULT_REDUCED_MULT = 0.75
DEFAULT_NOTIONAL = 10_000.0


def _mode_thresholds(mode: str) -> tuple[float, float]:
    """(throttle_at, restore_below) — DEMO is looser (virtual money)."""
    if (mode or "").upper() == "DEMO":
        return (0.20, 0.13)
    return (0.15, 0.10)


def _rolling_drawdown(pnls_recent_first: list[float], *, window: int,
                      notional: float) -> float:
    """Equity-based drawdown of the strategy's cumulative realized PnL over the
    last `window` closed trades. `pnls_recent_first` is most-recent-first (as
    the conviction evaluator produces it)."""
    recent = list(pnls_recent_first[:window])
    if len(recent) < 2:
        return 0.0
    oldest_first = list(reversed(recent))
    cum = 0.0
    rows: list[Any] = []
    for p in oldest_first:
        try:
            cum += float(p)
        except (TypeError, ValueError):
            continue
        rows.append(SimpleNamespace(combined_pnl=cum))
    dd, _peak, _cur = compute_drawdown_equity(rows, starting_equity=notional)
    return dd


class PerStrategyThrottle:
    def __init__(
        self,
        *,
        mode: str = "PAPER",
        audit_logger: Any = None,
        window: int = DEFAULT_WINDOW,
        reduced_mult: float = DEFAULT_REDUCED_MULT,
        notional: float = DEFAULT_NOTIONAL,
    ) -> None:
        self.mode = (mode or "PAPER").upper()
        self.audit_logger = audit_logger
        self.window = window
        self.reduced_mult = reduced_mult
        self.notional = notional
        self.throttle_at, self.restore_below = _mode_thresholds(self.mode)
        # strategy_id -> True while micro-throttled.
        self._throttled: set[str] = set()

    async def evaluate(
        self,
        per_strategy_pnls: dict[str, list[float]],
        slots: dict[str, Any],
    ) -> list[dict]:
        """Apply/restore the micro-throttle for each strategy. Returns the list
        of transitions (for tests + observability). Best-effort; never raises."""
        actions: list[dict] = []
        for sid, pnls in (per_strategy_pnls or {}).items():
            slot = slots.get(sid) if slots else None
            strat = getattr(slot, "strategy", None) if slot is not None else None
            if strat is None:
                continue
            try:
                dd = _rolling_drawdown(
                    pnls, window=self.window, notional=self.notional
                )
            except Exception:
                log.exception("per_strategy_throttle.dd_failed", extra={"sid": sid})
                continue

            active = sid in self._throttled
            if not active and dd >= self.throttle_at:
                strat.micro_throttle_mult = self.reduced_mult
                self._throttled.add(sid)
                actions.append({"strategy_id": sid, "action": "throttled", "dd": dd})
                await self._emit("STRATEGY_MICRO_THROTTLED", sid, dd)
            elif active and dd < self.restore_below:
                strat.micro_throttle_mult = 1.0
                self._throttled.discard(sid)
                actions.append({"strategy_id": sid, "action": "restored", "dd": dd})
                await self._emit("STRATEGY_MICRO_RESTORED", sid, dd)
        return actions

    async def _emit(self, action: str, sid: str, dd: float) -> None:
        if self.audit_logger is None:
            return
        try:
            await self.audit_logger.record(
                action=action,
                user="system",
                payload={
                    "strategy_id": sid,
                    "rolling_dd_pct": round(dd, 4),
                    "reduced_mult": self.reduced_mult,
                    "mode": self.mode,
                    "window": self.window,
                },
            )
        except Exception:
            log.exception("per_strategy_throttle.audit_failed", extra={"sid": sid})
