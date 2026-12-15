"""P.99 INC-4 — how did the previous run end?

Since P.95 a boot that finds `clean_shutdown` False raised the CRITICAL
PROCESS_RESTART_UNEXPECTED alert and an incident. On the operator's machine
all 8 of them were misleading: 4 orderly Windows shutdowns or restarts, 3 power
losses or host crashes, and 1 older installer run. The alert could not say
which, and its note claimed a keep-alive task relaunched the app when that
task did not even exist.

This module keeps the decision pure (and testable); `app/lifespan.py` gathers
the evidence and records the result:

    evidence                               action                              severity
    installer stop marker                  PROCESS_RESTART_BY_INSTALLER        INFO
    Windows session-end marker (pid match) PROCESS_RESTART_AFTER_OS_SESSION_END WARN
    neither                                PROCESS_RESTART_UNEXPECTED          CRITICAL

With no marker, the `cause` label compares the system boot time with the last
moment the previous run was alive: the computer restarted since then
(`pc_restarted_or_lost_power`) or it stayed up (`app_process_died`). The label
never changes the severity.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

ACTION_UNEXPECTED = "PROCESS_RESTART_UNEXPECTED"
ACTION_BY_INSTALLER = "PROCESS_RESTART_BY_INSTALLER"
ACTION_AFTER_OS_SESSION_END = "PROCESS_RESTART_AFTER_OS_SESSION_END"
ACTION_DUPLICATE_LAUNCH = "PROCESS_DUPLICATE_LAUNCH"

CAUSE_INSTALLER = "installer"
CAUSE_OS_SESSION_END = "windows_session_ended"
CAUSE_PC_RESTARTED = "pc_restarted_or_lost_power"
CAUSE_APP_DIED = "app_process_died"
CAUSE_PREVIOUS_STILL_ALIVE = "previous_instance_still_running"
CAUSE_UNKNOWN = "unknown"

_RELAUNCH_TAIL = (
    " The app was started again (at sign-in by the Startup shortcut, by the "
    "keep-alive task if one is installed, or by hand) with every LIVE gate "
    "unchanged, so trading may have resumed unattended. Check open positions "
    "and the audit log around the last-alive time."
)


@dataclass(frozen=True, slots=True)
class RestartVerdict:
    action: str
    severity: str  # "INFO" | "WARN" | "CRITICAL"
    cause: str

    @property
    def note(self) -> str:
        if self.action == ACTION_BY_INSTALLER:
            return (
                "the previous run ended without a clean teardown, and the "
                "installer's one-shot stop marker from an upgrade was "
                "consumed at this boot — treated as an installer-initiated "
                "replacement, not an unattended crash."
            )
        if self.action == ACTION_DUPLICATE_LAUNCH:
            return (
                "this process found the previous run's state marked "
                "not-cleanly-stopped, but that run's process is STILL ALIVE — "
                "so nothing crashed: a second copy of the app was launched on "
                "top of a healthy one. This boot is the duplicate and is "
                "standing down. No trading state was lost."
            )
        if self.action == ACTION_AFTER_OS_SESSION_END:
            return (
                "Windows ended the session (shut down, restarted, signed out "
                "or restarted for an update) while the app was running. Open "
                "positions kept their broker-side stop and target orders, but "
                "the max-hold sweep and the end-of-day flatten did not run "
                "while the app was closed. Check open positions."
            )
        if self.cause == CAUSE_PC_RESTARTED:
            return (
                "the previous run did not shut down cleanly, and the computer "
                "has started up since the app was last alive — a power loss, "
                "a host crash or a forced restart." + _RELAUNCH_TAIL
            )
        if self.cause == CAUSE_APP_DIED:
            return (
                "the previous run stopped without shutting down cleanly while "
                "the computer stayed on — the app crashed or was killed."
                + _RELAUNCH_TAIL
            )
        return "the previous run did not shut down cleanly." + _RELAUNCH_TAIL


def classify_previous_shutdown(
    *,
    clean: bool,
    first_ever: bool,
    installer_stop: bool,
    os_session_end: bool,
    last_alive_unix: float | None,
    boot_time_unix: float | None,
    previous_alive: bool = False,
) -> RestartVerdict | None:
    """The boot verdict, or None when there is nothing to report.

    `previous_alive` — P.104. The previous run's recorded pid is STILL a
    live instance of this app. Nothing crashed; this boot is a duplicate
    launch racing a healthy one. Checked before every crash verdict because
    "not cleanly stopped" is the normal state of a run that has not stopped
    at all: on 2026-09-22 a duplicate launch read the live instance's
    `clean_shutdown={"clean": False}` and reported it CRITICAL-crashed with
    `outage_s: 1` while it was demonstrably still trading.
    """
    if clean or first_ever:
        return None
    if previous_alive:
        return RestartVerdict(
            ACTION_DUPLICATE_LAUNCH, "WARN", CAUSE_PREVIOUS_STILL_ALIVE
        )
    if installer_stop:
        return RestartVerdict(ACTION_BY_INSTALLER, "INFO", CAUSE_INSTALLER)
    if os_session_end:
        return RestartVerdict(ACTION_AFTER_OS_SESSION_END, "WARN", CAUSE_OS_SESSION_END)
    if last_alive_unix is None or boot_time_unix is None:
        cause = CAUSE_UNKNOWN
    elif boot_time_unix > last_alive_unix:
        cause = CAUSE_PC_RESTARTED
    else:
        cause = CAUSE_APP_DIED
    return RestartVerdict(ACTION_UNEXPECTED, "CRITICAL", cause)


def last_alive_from_heartbeats(raw: Any) -> tuple[float | None, float | None]:
    """From the persisted `lifespan_task_heartbeats` dict: (the latest
    heartbeat of any loop, the `strategy_tick` heartbeat), as unix seconds."""
    if not isinstance(raw, dict):
        return None, None
    latest: float | None = None
    tick: float | None = None
    for name, entry in raw.items():
        if not isinstance(entry, dict):
            continue
        try:
            ts = float(entry.get("last_heartbeat_unix"))
        except (TypeError, ValueError):
            continue
        if ts <= 0:
            continue
        if latest is None or ts > latest:
            latest = ts
        if str(name) == "strategy_tick":
            tick = ts
    return latest, tick


def strategy_tick_from_state(raw: Any) -> float | None:
    """From the persisted `strategy_last_tick` value (`{"unix", "at"}`, written
    by lifespan's audit-cache loop): when the strategy loop last completed a
    trading tick, as unix seconds. It is its own key rather than a heartbeat
    because a heartbeat would read "dead" every night in /api/health/tasks
    while the loop idles outside market hours."""
    if not isinstance(raw, dict):
        return None
    try:
        ts = float(raw.get("unix"))
    except (TypeError, ValueError):
        return None
    return ts if ts > 0 else None


def system_boot_time_unix() -> float | None:
    """When the operating system last started, or None if unknowable."""
    try:
        import psutil  # type: ignore[import-not-found]

        return float(psutil.boot_time())
    except Exception:  # noqa: BLE001
        return None


def previous_process_alive(pid: Any, *, self_pid: int | None = None) -> bool:
    """Is the previous run's recorded pid STILL a live copy of this app?

    P.104 — used to tell a duplicate launch from a crash. A bare
    `psutil.pid_exists` is not enough: pids are recycled, so an unrelated
    process inheriting the number would read as "still alive". This also
    requires the executable name to match ours, and never matches this very
    process (a boot must not mistake itself for its predecessor).

    Returns False on any uncertainty — the caller then falls through to the
    existing crash classification, so this can only ever DOWNGRADE a false
    CRITICAL, never hide a real one.
    """
    try:
        pid_i = int(pid)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    me = self_pid if self_pid is not None else os.getpid()
    if pid_i <= 0 or pid_i == me:
        return False
    try:
        import psutil  # type: ignore[import-not-found]

        proc = psutil.Process(pid_i)
        if not proc.is_running():
            return False
        mine = psutil.Process(me).name()
        return bool(mine) and proc.name() == mine
    except Exception:  # noqa: BLE001 — unknowable → not a duplicate
        return False


def iso_or_none(unix: float | None) -> str | None:
    if unix is None:
        return None
    try:
        return datetime.fromtimestamp(float(unix), UTC).isoformat()
    except (OverflowError, OSError, ValueError, TypeError):
        return None
