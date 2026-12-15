"""P.97 post-ship audit — ONE throttle sleeve-setter for boot AND soft_restart.

The DrawdownThrottle de-risks by writing `slot.strategy.sleeve_pct` (the
field the sizer reads via `_sleeve_risk_multiplier`). P.97 review [25]
added an operator-lock clamp to the BOOT closure in lifespan.py — a
throttle RECOVERY restores its pre-throttle snapshot, which would
otherwise overwrite a lock the operator placed mid-throttle — but
`soft_restart` rebuilt its OWN closure without the clamp, so the
protection silently vanished after any runtime mode switch or credential
save (the recurring soft-restart-drops-wiring class). One helper used by
both call sites, so the two cannot drift apart again.

The setter reads the orchestrator + allocator FRESH from `state` on every
call (the P.72.R rule), so it also survives a later restart.
"""
from __future__ import annotations

from typing import Any, Callable


def make_throttle_sleeve_setter(
    state_getter: Callable[[], Any],
    *,
    fallback_orchestrator: Any = None,
):
    """Return an async `(strategy_id, sleeve) -> float | None` writer.

    * writes the STRATEGY's sleeve (p41.9.4 — StrategySlot has no
      `sleeve_pct` field);
    * never RAISES a sleeve above an active operator lock (the throttle
      may still cut BELOW it);
    * no-ops when no orchestrator exists (dashboard-only boot).

    P.101 review 20 — returns the sleeve it wrote (after the lock clamp),
    or None when it wrote nothing (no orchestrator, the strategy not
    registered), so the throttle's RECOVERY audit can say what each strategy
    runs at: it named the recorded sleeve even when a lock held it lower.
    """

    async def _setter(strategy_id: str, sleeve: float) -> float | None:
        state = state_getter()
        orch = getattr(state, "orchestrator", None) if state is not None else None
        if orch is None:
            orch = fallback_orchestrator
        if orch is None:
            return None
        slots = getattr(orch, "slots", None) or {}
        slot = slots.get(strategy_id)
        if slot is None:
            return None
        val = float(sleeve)
        alloc = getattr(state, "sleeve_allocator", None) if state is not None else None
        lock = None
        if alloc is not None:
            lock = (getattr(alloc, "_operator_locks", None) or {}).get(strategy_id)
        if lock is not None:
            try:
                val = min(val, float(lock))
            except (TypeError, ValueError):
                pass
        slot.strategy.sleeve_pct = val
        return val

    return _setter
