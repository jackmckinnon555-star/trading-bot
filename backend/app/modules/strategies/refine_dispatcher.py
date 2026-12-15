"""Per-strategy weekly dispatcher (P.27.4.5 / §P.27.D).

Tier-4 maturity calls for **per-strategy deep dives**: instead of one
6-hourly global critique scanning every strategy, alternate strategies
so each gets a focused weekly critique. Cheaper, more focused, higher
signal — Claude can spend its full token budget thinking about one
strategy's data instead of skimming five.

This module keeps the cadence dead-simple:
    - Maintain a round-robin index over the enabled-strategy list.
    - On each tick, pick the strategy at `index % len(strategies)`,
      pass it as `focus_strategy` to the analyzer.
    - Increment the index + persist to engine_state so we don't
      double-up on restart.

The lifespan periodic task wraps this dispatcher; the analyzer's
existing run_once accepts the `focus_strategy` arg already (P.27.D
upgrade).

Pure-mostly: `select_focus(strategies, index)` is a pure helper.
`tick()` is the only writer.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import structlog

log = structlog.get_logger("strategies.refine_dispatcher")


_STATE_KEY = "refine_dispatcher_state"


@dataclass(slots=True)
class DispatcherTick:
    """Returned from `tick()` so the lifespan loop can log + audit."""

    focus_strategy: str | None
    index: int
    n_strategies: int
    reason: str = ""


def select_focus(
    strategies: Sequence[str], *, index: int
) -> str | None:
    """Round-robin selector. Returns None when no strategies."""
    if not strategies:
        return None
    return strategies[index % len(strategies)]


class RefineDispatcher:
    """Weekly per-strategy round-robin scheduler. Lifespan calls
    `tick()` on the same cadence as the existing self-refine loop;
    the dispatcher selects which strategy to focus on this round."""

    def __init__(
        self,
        *,
        engine_state_repo,
        orchestrator=None,
    ) -> None:
        self.engine_state_repo = engine_state_repo
        self.orchestrator = orchestrator

    async def _enabled_strategies(self) -> list[str]:
        if self.orchestrator is None or not hasattr(self.orchestrator, "slots"):
            return []
        out: list[str] = []
        for sid, slot in self.orchestrator.slots.items():
            try:
                if getattr(slot, "enabled", False):
                    out.append(sid)
            except Exception:
                continue
        return sorted(out)  # deterministic order

    async def tick(
        self,
        *,
        strategies: Sequence[str] | None = None,
    ) -> DispatcherTick:
        if strategies is None:
            strategies = await self._enabled_strategies()
        strategies = list(strategies)
        if not strategies:
            return DispatcherTick(
                focus_strategy=None,
                index=0,
                n_strategies=0,
                reason="no enabled strategies",
            )

        # Pull persisted index.
        index = 0
        if self.engine_state_repo is not None:
            try:
                v = await self.engine_state_repo.get(_STATE_KEY)
                if isinstance(v, dict):
                    raw_idx = v.get("index", 0)
                    if isinstance(raw_idx, int):
                        index = max(0, raw_idx)
            except Exception:
                index = 0

        focus = select_focus(strategies, index=index)
        next_index = (index + 1) % len(strategies)

        if self.engine_state_repo is not None:
            try:
                await self.engine_state_repo.set(
                    _STATE_KEY,
                    {
                        "index": next_index,
                        "last_focus": focus,
                        "n_strategies": len(strategies),
                    },
                )
            except Exception as e:
                log.warning("refine_dispatcher.persist_err", err=str(e))

        return DispatcherTick(
            focus_strategy=focus,
            index=index,
            n_strategies=len(strategies),
            reason=f"round-robin {index}/{len(strategies)}",
        )
