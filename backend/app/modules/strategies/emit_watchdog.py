"""EmitWatchdog (P.41.E E9) — per-strategy emit-rate guardrail.

A misbehaving strategy could spam thousands of proposals per minute
(infinite loop, off-by-one in regime gate, NaN in confidence) and:
  - saturate the orchestrator's per-symbol lock contention
  - exhaust the LLM cost cap if those proposals trigger Tier-4 reviews
  - bury the audit log in noise that hides real signal

The watchdog tracks per-strategy proposal counts in a rolling 60-second
window. When any strategy exceeds its cap (default 100 emits/60s), the
orchestrator auto-disables it + writes a `STRATEGY_EMIT_STORM_AUTO_DISABLE`
audit row.

Operator can re-enable manually after investigating, OR the strategy
auto-recovers after a configurable cool-off (default 24h). The cool-off
state is held in-memory only; a process restart resets it.
"""
from __future__ import annotations

import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import structlog

log = structlog.get_logger("strategies.emit_watchdog")


@dataclass(slots=True)
class _StrategyState:
    # Monotonic timestamps (seconds) of recent emit attempts.
    timestamps: deque[float] = field(default_factory=deque)
    # When an auto-disable fires, store unix time so we don't keep
    # re-firing on every emit during the cool-off.
    disabled_until_monotonic: float = 0.0


class EmitWatchdog:
    """Per-strategy rolling-window emit-rate tracker.

    Usage (from orchestrator._handle_proposal):

        if not await watchdog.allow(strategy_id):
            return  # storm auto-disabled this strategy

    `allow()` returns True normally; False when the strategy was
    auto-disabled this call (caller should drop the proposal). The
    auto-disable side effects (orchestrator.disable + audit row) are
    fired from inside `allow()` so the caller doesn't need to know.
    """

    def __init__(
        self,
        *,
        window_seconds: float = 60.0,
        default_cap: int = 100,
        cool_off_seconds: float = 24 * 3600,
        per_strategy_cap: dict[str, int] | None = None,
        disable_callback: Callable[[str, str], None] | None = None,
        audit_callback: Callable[[str, str, dict], Awaitable[None]] | None = None,
        clock: Callable[[], float] | None = None,
    ):
        self.window_seconds = float(window_seconds)
        self.default_cap = int(default_cap)
        self.cool_off_seconds = float(cool_off_seconds)
        self.per_strategy_cap: dict[str, int] = dict(per_strategy_cap or {})
        self.disable_callback = disable_callback
        self.audit_callback = audit_callback
        self._clock = clock or time.monotonic
        self._states: dict[str, _StrategyState] = {}

    def cap_for(self, strategy_id: str) -> int:
        return self.per_strategy_cap.get(strategy_id, self.default_cap)

    def _state(self, strategy_id: str) -> _StrategyState:
        s = self._states.get(strategy_id)
        if s is None:
            s = _StrategyState()
            self._states[strategy_id] = s
        return s

    def _trim(self, state: _StrategyState, now: float) -> None:
        cutoff = now - self.window_seconds
        ts = state.timestamps
        while ts and ts[0] < cutoff:
            ts.popleft()

    def current_rate(self, strategy_id: str) -> int:
        """Number of emits in the current rolling window."""
        s = self._state(strategy_id)
        self._trim(s, self._clock())
        return len(s.timestamps)

    async def allow(self, strategy_id: str) -> bool:
        """Record an emit attempt + check the cap.

        Returns True when the strategy may proceed, False when the
        emit was the cap-breaching one (this call also fires the
        auto-disable side effect).
        """
        now = self._clock()
        s = self._state(strategy_id)

        # If we recently auto-disabled, refuse silently during cool-off.
        if s.disabled_until_monotonic > now:
            return False

        self._trim(s, now)
        s.timestamps.append(now)
        cap = self.cap_for(strategy_id)
        if len(s.timestamps) <= cap:
            return True

        # Cap breached — fire auto-disable + audit, and start cool-off.
        rate = len(s.timestamps)
        s.disabled_until_monotonic = now + self.cool_off_seconds
        s.timestamps.clear()  # prevent thrashing on every subsequent call

        log.warning(
            "emit_watchdog.storm_disabled",
            strategy_id=strategy_id,
            rate_per_window=rate,
            window_seconds=self.window_seconds,
            cap=cap,
            cool_off_seconds=self.cool_off_seconds,
        )

        if self.disable_callback is not None:
            try:
                self.disable_callback(
                    strategy_id,
                    f"emit_storm:{rate}_per_{int(self.window_seconds)}s",
                )
            except Exception as e:
                log.warning(
                    "emit_watchdog.disable_callback_err",
                    err=str(e),
                )

        if self.audit_callback is not None:
            try:
                await self.audit_callback(
                    "STRATEGY_EMIT_STORM_AUTO_DISABLE",
                    "system",
                    {
                        "strategy_id": strategy_id,
                        "rate_per_window": rate,
                        "window_seconds": self.window_seconds,
                        "cap": cap,
                        "cool_off_seconds": self.cool_off_seconds,
                    },
                )
            except Exception as e:
                log.warning(
                    "emit_watchdog.audit_callback_err",
                    err=str(e),
                )

        return False

    def manual_clear(self, strategy_id: str) -> None:
        """Reset state for a strategy (e.g. after operator re-enables)."""
        self._states.pop(strategy_id, None)
