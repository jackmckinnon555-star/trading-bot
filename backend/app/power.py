"""P.104 — keep Windows awake while the engine is actually trading.

The operator's machine sleeps after 15 minutes of idle even on wall power
(`powercfg` STANDBYIDLE AC = 0x384 = 900 s), and nothing in this app ever
asked it not to. Measured consequence: 185.9 hours asleep in 32 days —
24.2% of wall-clock — including two suspends that ran straight through the
market open (2026-08-25, 48 minutes past 09:30 ET; 2026-09-04, 21 minutes,
whose wake second is the `first_seen` of a DATA_FEED_DEGRADED incident).

A suspend is not a crash and not a loop failure: every task simply stops
existing in time, resumes fine, and leaves no log line across the gap. So
there was nothing to detect and nothing to fix — the host just wasn't
running the bot. This module removes the cause.

Scope, deliberately narrow:

  * `ES_SYSTEM_REQUIRED` only — the system stays awake, the DISPLAY is
    still free to switch off. We do not set `ES_DISPLAY_REQUIRED`; keeping
    a monitor lit all session is not our business.
  * Held ONLY while the engine is live and inside regular trading hours.
    Outside RTH the machine sleeps normally, which the operator explicitly
    wants — the PC being off is normal operation, not a failure.
  * Windows-only. Every other platform is a documented no-op, not an error.

The flag is per-thread and sticky (`ES_CONTINUOUS`), so it survives until
explicitly released; re-asserting it is harmless and idempotent, which is
what lets a plain polling loop own it safely.
"""
from __future__ import annotations

import os

import structlog

log = structlog.get_logger(__name__)

# winbase.h
ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001

_IS_WINDOWS = os.name == "nt"

# Last state we successfully applied, so transitions log once instead of
# every poll. None = never applied.
_held: bool | None = None


def supported() -> bool:
    """True when this platform can hold a wake lock at all."""
    return _IS_WINDOWS


def should_keep_awake(*, engine_up: bool, in_rth: bool) -> bool:
    """The whole policy, kept pure so it can be tested without a machine.

    Awake only while there is a live engine AND the market is open. Not
    "while the app is running": an idle app outside RTH has no reason to
    pin the host, and the operator wants normal sleep behaviour then.
    """
    return bool(engine_up and in_rth)


def _apply(flags: int) -> bool:
    try:
        import ctypes

        # Returns the PREVIOUS state, or 0 on failure.
        rc = ctypes.windll.kernel32.SetThreadExecutionState(  # type: ignore[attr-defined]
            ctypes.c_uint(flags)
        )
        return bool(rc)
    except Exception as e:  # noqa: BLE001 — a wake lock is best-effort
        log.warning("power.set_execution_state_failed", err=str(e))
        return False


def set_keep_awake(on: bool) -> bool | None:
    """Hold (or release) the system wake lock.

    Returns True when the requested state is in force, False when the call
    failed, and None when the platform has no such concept. Safe to call
    every poll — only a real transition is logged.
    """
    global _held
    if not _IS_WINDOWS:
        return None
    flags = ES_CONTINUOUS | ES_SYSTEM_REQUIRED if on else ES_CONTINUOUS
    ok = _apply(flags)
    if not ok:
        return False
    if _held != on:
        log.info(
            "power.keep_awake" if on else "power.keep_awake_released",
            note=(
                "holding the system awake while the engine trades "
                "(display may still sleep)"
                if on
                else "released — the machine may sleep normally"
            ),
        )
        _held = on
    return True


def is_held() -> bool:
    """Whether we currently believe the wake lock is held."""
    return bool(_held)


def release() -> None:
    """Drop the lock. Called on shutdown so a stopped app never pins the
    machine awake."""
    if _IS_WINDOWS and _held:
        set_keep_awake(False)
