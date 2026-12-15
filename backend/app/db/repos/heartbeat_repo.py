"""Heartbeat repository — periodic-task health tracking (P.28.A1+A6).

Each lifespan periodic loop bumps its heartbeat at the end of every
cycle. The `/api/health/tasks` endpoint reads the heartbeat dict and
computes per-task `alive` status as
`(now - last_heartbeat) < 2 * expected_interval_s`.

State persisted under `engine_state.lifespan_task_heartbeats` so the
status survives process restart (a stale heartbeat from before the
restart will mark the loop dead until it ticks again, which is the
correct behavior).

This repo wraps `EngineStateRepo` with typed accessors. It does NOT
introduce a new table — heartbeat data is small and bounded.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any


def heartbeat_state(row: Any) -> str:
    """P.103 (CG3) — one reading of a heartbeat row, the same as the
    dashboard's TASKS pill (frontend/src/lib/taskHealth.ts): "idle" (a row
    left from a loop this process does not run), "alive", "starting"
    (running, not beaten yet, inside its start-up grace) or "dead". The
    support agent's readers counted every not-alive row as dead, so during a
    relaunch's grace window they called the drawdown throttle (and, in DEMO,
    the reconciler) a dead real-money safety loop."""
    if getattr(row, "spawned", None) is False:
        return "idle"
    if bool(getattr(row, "alive", True)):
        return "alive"
    return "starting" if bool(getattr(row, "in_grace", False)) else "dead"


@dataclass(slots=True, frozen=True)
class HeartbeatRow:
    name: str
    last_heartbeat_unix: float
    last_heartbeat_iso: str
    expected_interval_s: int
    alive: bool
    # P.83 — the loop's last-cycle error summary (None = healthy). Lets a
    # ticks-but-fails loop surface its failure instead of reading green.
    last_error: str | None = None
    last_error_at: str | None = None
    # P.101 review 19 — whether THIS process started the loop behind the row
    # (None when the process never registered its loops: unit tests, old
    # callers). A row left over from a loop this session does not run is
    # 'not running this session', not a dead loop.
    spawned: bool | None = None
    # P.101 review 19 — True for the loops whose death or failure is a
    # real-money problem (SAFETY_HEARTBEATS).
    safety: bool = False
    # P.101 review 20 (LOOPS19-5) — a loop THIS process started less than one
    # tolerance ago whose row has not beaten yet (the row is the last
    # process's): starting, not dead. The same spawn grace the safety-loop
    # watchdog applies, so the TASKS pill and the health badge agree.
    in_grace: bool = False


_KEY = "lifespan_task_heartbeats"

# P.101 review 19 — loops whose death or silent failure leaves a real-money
# control unenforced: the daily-loss breaker, the drawdown throttle, the
# reconciler (the REST fill sync), the LIVE override-expiry enforcement and
# the equity writer the drawdown throttle reads. A dead or erroring row here
# colours the health badge and (dead) raises LOOP_HEARTBEAT_DEAD.
SAFETY_HEARTBEATS = frozenset({
    "breaker_loop",
    "drawdown_throttle_loop",
    "reconciler",
    "override_expiry_loop",
    "equity_writer_loop",
})

# P.101 review 17 — loops that no longer exist. P.48 replaced the weekly,
# monthly and annual baseline report crons with the unified
# `report_scheduler` loop, but their last heartbeats stayed persisted, so
# every install that ran them before P.48 reported three dead tasks forever
# (an amber "24/27 TASKS" with nothing wrong). They are dropped on load, and
# the next heartbeat write persists the store without them.
RETIRED_HEARTBEATS = frozenset({
    "baseline_weekly_report",
    "baseline_monthly_report",
    "baseline_annual_report",
})


class HeartbeatRepo:
    """Thin wrapper around engine_state_repo for periodic-task heartbeats."""

    def __init__(self, engine_state_repo) -> None:
        self._repo = engine_state_repo
        # In-memory cache so bump() is O(1) without an engine_state read.
        # Persisted to DB on every bump; the cache is rebuilt on first
        # read after process restart.
        self._cache: dict[str, dict[str, Any]] | None = None
        # P.101 review 19 — {heartbeat name: unix time the loop was started
        # in THIS process}. Empty = the process never registered its loops
        # (rows then carry spawned=None, the old behaviour).
        self._spawned: dict[str, float] = {}
        # P.101 review 20 (LOOPS19-1) — True once the process has registered
        # every loop it starts (see mark_registry_complete).
        self._registry_complete = False

    def mark_registry_complete(self) -> None:
        """P.101 review 20 (LOOPS19-1) — the process has registered every
        loop it starts. Until then a row's `spawned` is not a verdict: on a
        boot with no reconciler (DEMO, dashboard-only) the safety-loop
        watchdog's first pass ran before any loop was registered and read
        every stale row left by the last process as a dead loop."""
        self._registry_complete = True

    @property
    def registry_complete(self) -> bool:
        return self._registry_complete

    def note_spawned(self, *names: str) -> None:
        """P.101 review 19 — record that this process started the loop(s)
        that bump these heartbeat names. Idempotent; keeps the first time."""
        now = datetime.now(UTC).timestamp()
        for n in names:
            if n and n not in self._spawned:
                self._spawned[str(n)] = now

    def spawned_at(self, name: str) -> float | None:
        return self._spawned.get(name)

    def note_stopped(self, *names: str) -> None:
        """P.101 review 19 — the loop(s) were stopped on purpose (the
        reconciler on a switch to DEMO); their rows read 'not running this
        session' instead of raising a dead-loop alarm."""
        for n in names:
            self._spawned.pop(str(n), None)

    async def _load(self) -> dict[str, dict[str, Any]]:
        if self._cache is None:
            raw = await self._repo.get(_KEY) or {}
            if not isinstance(raw, dict):
                raw = {}
            self._cache = {str(k): dict(v) for k, v in raw.items()
                            if isinstance(v, dict)
                            and str(k) not in RETIRED_HEARTBEATS}
        return self._cache

    async def bump(
        self,
        name: str,
        *,
        expected_interval_s: int = 0,
        last_error: str | None = None,
        keep_error: bool = False,
    ) -> None:
        """Record a heartbeat tick for `name`. `expected_interval_s` is
        the loop's nominal cadence; alive-check uses 2× this. Pass 0 to
        leave whatever was previously recorded (e.g. on first call after
        a restart from cached value).

        P.83 — `last_error`: a short error summary from the loop's last
        cycle. A loop that ticks-but-fails used to read healthy forever
        (the report scheduler bumped unconditionally even when every
        cadence raised); passing the error here makes the failure visible
        on `/api/health`. Passing None CLEARS a prior error.

        P.101 review 19 — `keep_error=True` (with last_error None) keeps
        the prior error: a boot or idle beat says the loop is alive without
        wiping a failure it has not yet cleared by a successful run."""
        cache = await self._load()
        now = datetime.now(UTC)
        prior = cache.get(name, {})
        interval = expected_interval_s or int(prior.get("expected_interval_s", 0))
        entry: dict[str, Any] = {
            "last_heartbeat_unix": now.timestamp(),
            "last_heartbeat_iso": now.isoformat(),
            "expected_interval_s": interval,
        }
        if last_error:
            entry["last_error"] = str(last_error)[:400]
            entry["last_error_at"] = now.isoformat()
        elif keep_error and prior.get("last_error"):
            entry["last_error"] = prior.get("last_error")
            entry["last_error_at"] = prior.get("last_error_at")
        cache[name] = entry
        try:
            await self._repo.set(_KEY, cache)
        except Exception:
            # Don't let a heartbeat write fail the loop; the in-memory
            # cache still tracks the latest tick.
            pass

    async def record_error(self, name: str, err: str) -> None:
        """P.101 review 19 — record a failed cycle WITHOUT refreshing the
        beat: the row keeps ageing towards dead while it says why. For loops
        that deliberately skip the bump on failure (the backup loop)."""
        cache = await self._load()
        now = datetime.now(UTC)
        entry = dict(cache.get(name) or {})
        entry.setdefault("last_heartbeat_unix", 0.0)
        entry.setdefault("last_heartbeat_iso", "")
        entry.setdefault("expected_interval_s", 0)
        entry["last_error"] = str(err)[:400]
        entry["last_error_at"] = now.isoformat()
        cache[name] = entry
        try:
            await self._repo.set(_KEY, cache)
        except Exception:
            pass

    async def forget(self, name: str) -> None:
        """P.101 review 19 — drop a row (a loop this process will never
        run). Persisted on the next write."""
        cache = await self._load()
        if cache.pop(name, None) is not None:
            try:
                await self._repo.set(_KEY, cache)
            except Exception:
                pass

    async def list_all(self) -> list[HeartbeatRow]:
        cache = await self._load()
        now_unix = datetime.now(UTC).timestamp()
        rows: list[HeartbeatRow] = []
        registered = bool(self._spawned)
        for name, payload in sorted(cache.items()):
            last_unix = float(payload.get("last_heartbeat_unix", 0.0))
            interval = int(payload.get("expected_interval_s", 0))
            # alive when last tick is within 2× expected cadence. If the
            # interval is 0 (loop hasn't declared cadence) treat as a
            # 1-hour fallback.
            tolerance_s = max(120, 2 * interval) if interval > 0 else 3600
            alive = (now_unix - last_unix) < tolerance_s
            sp = self._spawned.get(name)
            in_grace = (
                not alive and sp is not None and (now_unix - sp) < tolerance_s
            )
            rows.append(
                HeartbeatRow(
                    name=name,
                    last_heartbeat_unix=last_unix,
                    last_heartbeat_iso=str(payload.get("last_heartbeat_iso", "")),
                    expected_interval_s=interval,
                    alive=alive,
                    last_error=payload.get("last_error"),
                    last_error_at=payload.get("last_error_at"),
                    spawned=(name in self._spawned) if registered else None,
                    safety=name in SAFETY_HEARTBEATS,
                    in_grace=in_grace,
                )
            )
        return rows

    async def get(self, name: str) -> HeartbeatRow | None:
        for row in await self.list_all():
            if row.name == name:
                return row
        return None
