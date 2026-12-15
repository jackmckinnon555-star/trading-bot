"""7-gate LIVE defense — the ONE evaluator for every real-money decision.

P.91 — this class is consulted in THREE places (all through the single
`app.state.live_lock` instance):

  * `GET  /api/mode`            — advisory (`can_live` + blockers)
  * `POST /api/mode/live`       — the CONNECT decision: every gate marked
                                  `required_for_connect` must pass
  * every LIVE `PaperExecutor.submit` — the ORDER decision: ALL seven gates
                                  (report cached ≤30 s; exceptions FAIL CLOSED)

FIVE of the seven are required to CONNECT (`REQUIRED_FOR_CONNECT`); the
other two — `unlock_flag` and `engine_kill` — are ORDER-time only, because
connecting a real account while the engine is killed or un-armed is
harmless. The seven gates:
  1. `env`         LIVE trading enabled — the persisted in-app toggle
                   (`engine_state.live_trading_enabled`, set from the
                   readiness panel with a typed confirm). It lives in the
                   per-user database, OUTSIDE the install directory, so it
                   survives restarts, mode switches and installer upgrades:
                   enabling LIVE is a once-per-machine act. Precisely it is
                   per WINDOWS USER — the paths derive from APP_NAME /
                   APP_AUTHOR only, so a second install under the same
                   account shares the setting and a different account
                   shares nothing. A headless
                   or server deployment can instead set the env var
                   `LIVE_TRADING_ENABLED=1`; the two are OR'd.
  2. `key`         a LIVE-account key is saved AND was verified against the
                   real-money host (`engine_state.live_key_verified`, stamped by
                   the credential test; the key's last-4 must still match)
  3. `unlock_flag` "Armed for today" — a flag dated TODAY. NOT required to
                   connect; required for every real-money ORDER. Written by the
                   in-app "Arm LIVE for today" action, never by a shell script.
  4. `quiz`        the in-app live-trading quiz passed within 30 days
  5. `kill_flag`   no ACTIVE kill flag (an `until=` in the past is fine)
  6. `account`     the live broker account is usable — status ACTIVE, not
                   trading/account-blocked, equity > 0 (from the live client
                   when one exists, else the verified profile from gate 2)
  7. `engine_kill` the IN-MEMORY engine kill state is not engaged (P.100
                   P0.5). The -5% FLATTEN tier engages the kill switch and
                   pauses the engine but its short-dated flag can be
                   cleared, and a `soft_restart` / one press of Start drops
                   the in-memory kill — this gate reads that state LIVE
                   (re-checked on every `report_cached()`, like the kill
                   FILE) so a killed engine cannot place an order.
                   NOT required to connect.

Flag files live under `paths.user_data_dir()` (P.91 — they used to be
process-CWD-relative `data/…`, which meant the packaged app and the
onboarding endpoint read DIFFERENT files). A legacy CWD kill flag is still
honored on reads and copied forward once at boot (`migrate_legacy_kill_flag`).

Tests may still monkeypatch the module-level `KILL_FLAG` / `UNLOCK_FLAG` /
`QUIZ_FLAG` / `DATA_DIR` attributes: when set (not None) they win over the
paths.py resolution — same seam as before.
"""
from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import structlog

log = structlog.get_logger("executor.live_lock")

# Test seams — None means "resolve via app.paths at call time".
DATA_DIR: Path | None = None
UNLOCK_FLAG: Path | None = None
KILL_FLAG: Path | None = None
QUIZ_FLAG: Path | None = None
QUIZ_VALIDITY_DAYS = 30

# The pre-P.91 CWD-relative locations (read-only compatibility).
_LEGACY_DIR = Path("data")
_LEGACY_KILL = _LEGACY_DIR / "live_trading_kill.flag"

# Gate keys (stable identifiers the API + UI key off).
GATE_ENV = "env"
GATE_KEY = "key"
GATE_UNLOCK = "unlock_flag"
GATE_QUIZ = "quiz"
GATE_KILL = "kill_flag"
GATE_ACCOUNT = "account"
# P.100 P0.5 — gate 7. The FLATTEN tier (-5%) engages the kill switch and
# pauses the engine but writes no kill FILE, and gates 1-6 read the file.
# A `soft_restart` or one press of Start cleared the in-memory kill while
# every gate still reported green. ORDER-time only: connecting with the
# engine killed is harmless; placing a real-money order is not.
GATE_ENGINE_KILL = "engine_kill"

GATE_LABELS: dict[str, str] = {
    # P.105 B — the label is surfaced VERBATIM as a mode-switch blocker, and
    # naming an environment variable first told the operator that enabling
    # LIVE is something done outside the app. It is not: the in-app toggle
    # is the way, it is stored per machine, and it survives upgrades.
    GATE_ENV: "LIVE trading enabled (in-app toggle)",
    GATE_KEY: "LIVE account key saved + verified",
    GATE_UNLOCK: "Armed for today",
    GATE_QUIZ: "Live-trading quiz passed within 30 days",
    GATE_KILL: "No active kill flag",
    GATE_ACCOUNT: "Live account usable (ACTIVE, not blocked)",
    GATE_ENGINE_KILL: "Engine kill switch not engaged",
}
GATE_HINTS: dict[str, str] = {
    GATE_ENV: (
        "Press 'Enable…' in the 'Go LIVE' panel and type the confirm "
        "phrase. It is stored for this user on this machine and stays on "
        "across restarts, mode switches and installer upgrades — you "
        "enable it once. (A headless or server deployment can instead set "
        "LIVE_TRADING_ENABLED=1 in its environment.)"
    ),
    GATE_KEY: (
        "Save your LIVE-account key under Settings → Credentials → LIVE "
        "account and press 'Test connection' — the probe against the "
        "real-money host is what verifies it."
    ),
    GATE_UNLOCK: (
        # P.103 (G4) — the button's own label.
        "Press 'Arm for today' in the 'Go LIVE' panel. Required for "
        "every real-money order; re-arm each trading day. Not required to "
        "connect."
    ),
    GATE_QUIZ: "Take the 5-question live-trading quiz in the 'Go LIVE' panel.",
    GATE_KILL: (
        "Either no kill flag, or its `until=` is in the past. A daily-loss "
        "KILL tier writes one; clear it from the 'Go LIVE' panel once you've "
        "reviewed the cause."
    ),
    GATE_ACCOUNT: (
        "The broker must report the live account ACTIVE and not "
        "trading/account-blocked with positive equity."
    ),
    GATE_ENGINE_KILL: (
        "The engine's kill switch is engaged (a -5% daily-loss FLATTEN, "
        "a drawdown kill, or the operator's KILL button). Press Start "
        "once you have reviewed the cause; a -5% flag self-clears at the "
        "next session open."
    ),
}
# Gate 3 (armed today) is an ORDER-time requirement only.
# P.95 P2 — ONE definition of "today" for the trading day.
#
# The arm flag used machine-local `date.today()` while the LIVE daily
# counters (`paper.py::_roll_live_day`) used ET. Identical for a
# Mountain-time operator, and wrong for anyone whose local date rolls
# during 09:30-16:00 ET: a UTC-set or eastern machine crosses local
# midnight mid-session, so a flag armed that morning stops matching and
# every later real-money order is refused. The trading day belongs to the
# MARKET, so both key on ET.
_ET_TZ = ZoneInfo("America/New_York")


def et_today() -> date:
    """Today's date in US market time, regardless of the machine's zone."""
    return datetime.now(_ET_TZ).date()


# GATE_ENGINE_KILL, like GATE_UNLOCK, is an ORDER-time requirement only.
REQUIRED_FOR_CONNECT: frozenset[str] = frozenset(
    {GATE_ENV, GATE_KEY, GATE_QUIZ, GATE_KILL, GATE_ACCOUNT}
)


def _resolve(override: Path | None, default: Callable[[], Path]) -> Path:
    if override is not None:
        return override
    return default()


def _data_dir() -> Path:
    from app import paths

    return _resolve(DATA_DIR, paths.user_data_dir)


def unlock_flag_file() -> Path:
    from app import paths

    return _resolve(UNLOCK_FLAG, paths.unlock_flag_path)


def kill_flag_file() -> Path:
    from app import paths

    return _resolve(KILL_FLAG, paths.kill_flag_path)


def quiz_flag_file() -> Path:
    from app import paths

    return _resolve(QUIZ_FLAG, paths.quiz_completed_path)


def _kill_flag_candidates() -> list[Path]:
    """The canonical file first, then the legacy CWD file (read-only).

    P.91 review B2-08 — when the `KILL_FLAG` test seam is pinned, the
    caller wants an ISOLATED flag location; a stray CWD-relative
    `data/live_trading_kill.flag` left by an earlier run must not leak
    into it (environment-dependent test results). Production (seam None)
    always honors the legacy file."""
    primary = kill_flag_file()
    if KILL_FLAG is not None:
        return [primary]
    out = [primary]
    try:
        legacy = _LEGACY_KILL
        if legacy.resolve() != primary.resolve():
            out.append(legacy)
    except Exception:
        out.append(_LEGACY_KILL)
    return out


def _kill_flag_state() -> tuple[bool, str | None, str | None]:
    """Read the kill flag (canonical + legacy) → `(active, detail, why)`.

    `active` is True when ANY candidate file exists with an `until=` in the
    future, with no `until=` at all, or with an unreadable body (fail
    closed). An expired flag is NOT active (detail "expired — ok to clear")
    but the remaining candidates are still checked. `detail` is the
    operator-facing gate detail; `why` the machine reason for `failed[]`.
    Pure file I/O — cheap enough to call on every LIVE submit
    (P.91 review B2-19).
    """
    detail: str | None = None
    for kf in _kill_flag_candidates():
        if not kf.exists():
            continue
        try:
            content = kf.read_text().strip()
            iso: str | None = None
            # P.91 Batch 6 — the flag body also carries `tier=` / `reason=`
            # (P.45.AA). Surface them in the gate detail: the readiness
            # panel is now the ONLY place this flag is shown, and "active
            # until <date>" without WHY is not enough to act on.
            extra: list[str] = []
            for line in content.splitlines():
                line = line.strip()
                if line.startswith("until=") and iso is None:
                    iso = line[len("until="):]
                elif line.startswith("tier="):
                    extra.append(line[len("tier="):].strip())
                elif line.startswith("reason="):
                    extra.append(line[len("reason="):].strip())
            suffix = f" ({' — '.join(x for x in extra if x)})" if extra else ""
            if iso is None:
                return True, f"active (no expiry){suffix}", "kill_flag_active"
            until = datetime.fromisoformat(iso)
            if until.tzinfo is None:
                until = until.replace(tzinfo=UTC)
            if datetime.now(UTC) < until:
                return (
                    True,
                    f"active until {iso}{suffix}",
                    f"kill_flag_active_until({iso})",
                )
            detail = "expired — ok to clear"
        except Exception as e:  # noqa: BLE001
            return True, "unreadable", f"kill_flag_unreadable({e})"
    return False, detail, None


def migrate_legacy_kill_flag() -> bool:
    """P.91 — copy an ACTIVE legacy CWD kill flag into the canonical
    location once (never delete the legacy file — a running older build
    may still read it). Returns True when a copy happened."""
    try:
        primary = kill_flag_file()
        legacy = _LEGACY_KILL
        if not legacy.exists() or legacy.resolve() == primary.resolve():
            return False
        if primary.exists():
            return False
        primary.parent.mkdir(parents=True, exist_ok=True)
        primary.write_text(legacy.read_text())
        log.warning(
            "live_lock.legacy_kill_flag_migrated",
            src=str(legacy),
            dst=str(primary),
        )
        return True
    except Exception as e:  # noqa: BLE001
        log.warning("live_lock.legacy_kill_flag_migrate_err", err=str(e))
        return False


@dataclass(slots=True)
class Gate:
    key: str
    label: str
    passing: bool
    hint: str
    required_for_connect: bool
    detail: str | None = None
    # P.105 D — this gate failed because its evidence could not be READ, not
    # because the operator has not done the thing. Both fail closed, and the
    # distinction is invisible to a red pill: an operator who enabled LIVE
    # yesterday and hits a DB hiccup today sees the same "TODO" as one who
    # never enabled it, and concludes the setting reverted itself.
    unreadable: bool = False
    # P.105 review (critic) — WHICH source satisfied this gate. Gate 1 has
    # two that are not interchangeable: the in-app toggle (which the panel's
    # "Turn off" can actually turn off) and an out-of-app environment /
    # settings value (which it cannot). Attributing the second to the first
    # gave the operator a button that silently does nothing to the
    # real-money master switch. None where the distinction has no meaning.
    source: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "passing": self.passing,
            "hint": self.hint,
            "required_for_connect": self.required_for_connect,
            "detail": self.detail,
            "unreadable": self.unreadable,
            "source": self.source,
        }


@dataclass(slots=True)
class LiveLockReport:
    unlocked: bool
    failed: list[str]
    details: dict[str, str]
    gates: list[Gate] = field(default_factory=list)

    @property
    def connect_ready(self) -> bool:
        # P.96 review — `all()` over an EMPTY gate list is vacuously True,
        # so a degenerate zero-gate report would answer `can_live: true`.
        # Unreachable through `is_unlocked()`/`_fail_closed_report` (both
        # always emit 6 gates), but `api/live_lock.py` guards this exact
        # shape defensively while the dataclass did not — hold the
        # invariant here too. Fail closed on no evidence.
        return bool(self.gates) and all(
            g.passing for g in self.gates if g.required_for_connect
        )

    @property
    def orders_ready(self) -> bool:
        """P.95 A5 — ready only if BOTH sources agree.

        This report carries two independently-derived notions of ready:
        `unlocked` (computed as `not failed`) and the gate-passing list. A
        gate-evaluation error can populate `failed` WITHOUT failing its
        gate, producing `unlocked=False` alongside an EMPTY blocker list —
        and `PaperExecutor.submit` decides on the blocker list, so real
        orders flowed while the readiness panel rendered red.

        Rather than chase each way the two can drift apart, require both.
        Fails CLOSED in either direction. (P.96 — and on an empty gate
        list, mirroring `connect_ready`.)
        """
        return (
            self.unlocked
            and bool(self.gates)
            and all(g.passing for g in self.gates)
        )

    def connect_blockers(self) -> list[str]:
        labels = [
            g.label for g in self.gates if g.required_for_connect and not g.passing
        ]
        return self._reconcile(labels, self.connect_ready)

    def order_blockers(self) -> list[str]:
        labels = [g.label for g in self.gates if not g.passing]
        return self._reconcile(labels, self.orders_ready, self.failed)

    @staticmethod
    def _reconcile(
        labels: list[str], ready: bool, failed: list[str] | None = None
    ) -> list[str]:
        """Guarantee `bool(blockers) == (not ready)`.

        A report that disagrees with itself is, by itself, a reason to
        refuse — surfacing the underlying `failed` reasons when we have
        them so the operator sees WHY rather than a bare sentinel.
        """
        if labels or ready:
            return labels
        return list(failed or []) or ["lock_report_inconsistent"]


EngineKilledFn = Callable[[], bool | Awaitable[bool]]
LiveEnabledFn = Callable[[], bool | Awaitable[bool]]
# P.105 D — notified with the exception type whenever the persisted LIVE
# toggle cannot be read, so the wiring layer can audit it and surface it.
ToggleErrorFn = Callable[[str], None | Awaitable[None]]
KeyVerifiedFn = Callable[[], dict[str, Any] | None | Awaitable[dict[str, Any] | None]]
AccountCheckFn = Callable[[], tuple[bool, str] | Awaitable[tuple[bool, str]]]


async def _maybe_await(v: Any) -> Any:
    if asyncio.iscoroutine(v) or isinstance(v, asyncio.Future):
        return await v
    return v


class LiveTradingLock:
    """The single LIVE evaluator. Construct ONCE (lifespan) and share.

    `live_enabled`  → bool: the persisted in-app toggle (env is OR'd in here)
    `key_verified`  → dict|None: engine_state.live_key_verified, already
                      compared against the CURRENT live-slot key by the caller
                      (the callable returns None when they don't match)
    `account_check` → (ok, detail): the live account usable?
    """

    def __init__(
        self,
        *,
        live_enabled: LiveEnabledFn | None = None,
        key_verified: KeyVerifiedFn | None = None,
        account_check: AccountCheckFn | None = None,
        engine_killed: EngineKilledFn | None = None,
        cache_ttl_s: float = 30.0,
        on_invalidate: Callable[[], None] | None = None,
        on_toggle_error: ToggleErrorFn | None = None,
        env_override: LiveEnabledFn | None = None,
    ):
        # P.105 review (critic) — an OUT-OF-APP enable signal (the
        # `live_trading_enabled` setting, which pydantic fills from the env
        # var or a .env file). It used to be OR'd into `live_enabled` by the
        # wiring layer, so the gate credited it to the in-app toggle: a
        # deployment enabled by `LIVE_TRADING_ENABLED=true` (or by a .env,
        # neither of which is the literal "1" this module looks for) read as
        # "in-app toggle", and the panel offered a Turn-off button that
        # could not turn it off. Kept separate so the gate can say which.
        self.env_override = env_override
        self.live_enabled = live_enabled
        self.key_verified = key_verified
        self.account_check = account_check
        # P.105 D — the ONE path that can turn LIVE off without the operator
        # doing anything is an unreadable `engine_state.live_trading_enabled`.
        # Failing closed there is correct and must not change; being silent
        # about it is not.
        self.on_toggle_error = on_toggle_error
        # P.100 P0.5 — reads the LIVE kill state (in memory, not the file).
        # Late-bound by the wiring layer so a `soft_restart` rebuild is
        # followed automatically. Absent (every pre-P.100 construction) →
        # the gate passes, so nothing regresses on a lock that cannot
        # evaluate it.
        self.engine_killed = engine_killed
        self.cache_ttl_s = float(cache_ttl_s)
        # Optional hook so the wiring layer can drop ITS caches (e.g. the
        # broker account probe) whenever the report cache is dropped.
        self._on_invalidate = on_invalidate
        self._cached: LiveLockReport | None = None
        self._cached_at: float = 0.0
        # P.91 review B2-20 — generation counter: an `invalidate()` that
        # lands WHILE an evaluation is in flight must win over that
        # evaluation's (now stale) result. Without it a disarm / toggle-off /
        # kill-clear racing a slow gate-6 account probe was silently
        # overwritten by the pre-invalidate report for up to `cache_ttl_s`.
        self._gen: int = 0

    # ─────────────────────── evaluation ───────────────────────

    def invalidate(self) -> None:
        """Drop the cached report (arm / toggle / kill-clear / quiz /
        credential test / mode switch)."""
        self._gen += 1
        self._cached = None
        self._cached_at = 0.0
        if self._on_invalidate is not None:
            try:
                self._on_invalidate()
            except Exception as e:  # noqa: BLE001
                log.warning("live_lock.on_invalidate_err", err=str(e))

    async def report_cached(self) -> LiveLockReport:
        """The submit-time entry point: ≤`cache_ttl_s` old. A failure to
        evaluate FAILS CLOSED (a report with every gate failing).

        P.91 review B2-19 — the KILL FLAG is re-read from disk on EVERY
        call, even when a fresh report is cached: the DailyLossBreaker (and
        any other writer — another process, an operator editing the file)
        writes the flag through the static helper and cannot reach this
        instance to invalidate it, and a real-money order must never ride a
        30-second-old "unlocked" report past a fresh KILL. The re-check is
        a single file stat + read; when it finds an ACTIVE flag behind an
        unlocked cached report the cache is dropped and re-evaluated.
        """
        now = time.monotonic()
        if self._cached is not None and (now - self._cached_at) < self.cache_ttl_s:
            cached = self._cached
            # A cached report that already FAILS the kill gate can only get
            # stricter — serve it. One that PASSES must be re-checked against
            # the file right now.
            if not self._gate_passing(cached, GATE_KILL) or not self._gate_passing(
                cached, GATE_ENGINE_KILL
            ):
                return cached
            active, _detail, _why = _kill_flag_state()
            if not active and not await self._engine_kill_engaged():
                return cached
            log.warning("live_lock.kill_seen_behind_cached_report")
            self._gen += 1
            self._cached = None
            self._cached_at = 0.0
        for _attempt in range(2):
            gen = self._gen
            try:
                rep = await self.is_unlocked()
            except Exception as e:  # noqa: BLE001 — never let a gate error open the door
                log.error("live_lock.evaluate_err_fail_closed", err=str(e))
                rep = self._fail_closed_report(f"lock_evaluate_error({type(e).__name__})")
            if gen == self._gen:
                self._cached = rep
                self._cached_at = time.monotonic()
                return rep
            # Something invalidated us mid-flight (disarm / toggle-off / kill /
            # credential change). This evaluation read PRE-invalidate state
            # and may say "unlocked" for a lock that is now closed — never
            # store it and never hand it to the caller; re-evaluate once.
            log.info("live_lock.report_discarded_after_invalidate")
        # Invalidated twice while evaluating: the lock state is churning
        # (operator actions in flight). Fail CLOSED for this caller; the next
        # submit re-evaluates from scratch.
        return self._fail_closed_report("lock_state_changed_mid_evaluation")

    @staticmethod
    def _fail_closed_report(reason: str) -> LiveLockReport:
        return LiveLockReport(
            unlocked=False,
            failed=[reason],
            details={},
            gates=[
                Gate(k, GATE_LABELS[k], False, GATE_HINTS[k], k in REQUIRED_FOR_CONNECT,
                     "lock evaluation error — failing closed", unreadable=True)
                for k in GATE_LABELS
            ],
        )

    async def _engine_kill_engaged(self) -> bool:
        """P.100 P0.5 — the in-memory kill state, re-read on every
        `report_cached()` call exactly like the kill FILE. A real-money
        order must never ride a 30-second-old 'unlocked' report past a
        kill the breaker engaged two seconds ago. Fails CLOSED."""
        if self.engine_killed is None:
            return False
        try:
            return bool(await _maybe_await(self.engine_killed()))
        except Exception as e:  # noqa: BLE001
            log.warning("live_lock.engine_kill_check_err", err=str(e))
            return True

    @staticmethod
    def _gate_passing(rep: LiveLockReport, key: str) -> bool:
        for g in rep.gates:
            if g.key == key:
                return bool(g.passing)
        return False

    async def is_unlocked(self) -> LiveLockReport:
        failed: list[str] = []
        details: dict[str, str] = {}
        gates: list[Gate] = []

        def _gate(
            key: str,
            passing: bool,
            detail: str | None = None,
            *,
            unreadable: bool = False,
            source: str | None = None,
        ) -> None:
            gates.append(
                Gate(
                    key=key,
                    label=GATE_LABELS[key],
                    passing=passing,
                    hint=GATE_HINTS[key],
                    required_for_connect=key in REQUIRED_FOR_CONNECT,
                    detail=detail,
                    unreadable=unreadable,
                    source=source,
                )
            )

        # 1. LIVE trading enabled (env OR persisted toggle)
        env_on = os.getenv("LIVE_TRADING_ENABLED") == "1"
        if not env_on and self.env_override is not None:
            # An out-of-app enable signal. A failure to read it means "not
            # enabled that way" — the conservative answer, and the toggle is
            # still consulted below, so this can only ever refuse more.
            try:
                env_on = bool(await _maybe_await(self.env_override()))
            except Exception as e:  # noqa: BLE001
                log.warning("live_lock.env_override_err", err=str(e))
        toggle_on = False
        toggle_err: str | None = None
        if self.live_enabled is not None:
            try:
                toggle_on = bool(await _maybe_await(self.live_enabled()))
            except Exception as e:  # noqa: BLE001
                toggle_err = type(e).__name__
                failed.append(f"live_enabled_check_err({toggle_err})")
        if toggle_err is not None:
            # P.95 A5 — FAIL CLOSED. This used to pass the gate whenever the
            # env var was set, so a storage error reading the persisted
            # toggle produced `unlocked=False` with an empty blocker list —
            # and real orders flowed while the panel read red. A DB failure
            # here is also the class that affects the LIVE daily counters
            # and the persisted limits, so refusing orders for the seconds
            # until it recovers costs nothing.
            details["env"] = f"unreadable ({toggle_err})"
            _gate(
                GATE_ENV,
                False,
                f"the in-app LIVE toggle could not be read ({toggle_err}) — "
                "this is NOT 'off'; nothing in the app has changed it",
                unreadable=True,
            )
            # P.105 D — tell the wiring layer so it can audit + surface it.
            # A silent revert is indistinguishable from "never enabled".
            if self.on_toggle_error is not None:
                try:
                    await _maybe_await(self.on_toggle_error(toggle_err))
                except Exception as e:  # noqa: BLE001 — never break the gate
                    log.warning("live_lock.on_toggle_error_err", err=str(e))
        elif env_on or toggle_on:
            details["env"] = "ok"
            # The in-app toggle wins the attribution when it is on: it is
            # the one the operator set and the one the panel can turn off.
            if toggle_on:
                _gate(GATE_ENV, True, "in-app toggle", source="toggle")
            else:
                _gate(
                    GATE_ENV,
                    True,
                    "enabled outside the app (environment) — the in-app "
                    "toggle is off and cannot switch this off",
                    source="env",
                )
        else:
            # P.105 B — the old reason string was `env_var_LIVE_TRADING_ENABLED
            # _not_1`, emitted even when the operator had never touched an env
            # var and had simply not pressed Enable. It was the literal text a
            # PAPER operator read in `lock-status.failed` and in the
            # mode-switch 409, and it named the wrong thing to go do.
            failed.append("live_trading_not_enabled")
            _gate(GATE_ENV, False, "not enabled on this machine yet")

        # 2. LIVE key saved + verified against the live host
        verified: dict[str, Any] | None = None
        if self.key_verified is not None:
            try:
                verified = await _maybe_await(self.key_verified())
            except Exception as e:  # noqa: BLE001
                failed.append(f"live_key_check_err({type(e).__name__})")
                verified = None
        if verified:
            details["key"] = "ok"
            at = str(verified.get("at") or "")
            _gate(GATE_KEY, True, f"verified {at[:19]}" if at else "verified")
        else:
            failed.append("live_key_not_verified")
            _gate(GATE_KEY, False, "no verified LIVE-account key")

        # 3. Daily unlock flag (armed for today) — ORDER-time only
        uf = unlock_flag_file()
        if not uf.exists():
            failed.append("unlock_flag_missing")
            _gate(GATE_UNLOCK, False, "not armed today")
        else:
            try:
                content = uf.read_text().strip()
                d = date.fromisoformat(content[:10])
                if d != et_today():
                    failed.append(f"unlock_flag_stale_date({d.isoformat()})")
                    _gate(GATE_UNLOCK, False, f"armed on {d.isoformat()}, not today")
                else:
                    details["unlock_flag"] = "ok"
                    _gate(GATE_UNLOCK, True, f"armed {d.isoformat()}")
            except Exception as e:  # noqa: BLE001
                failed.append(f"unlock_flag_unreadable({e})")
                _gate(GATE_UNLOCK, False, "unreadable flag")

        # 4. Quiz freshness
        qf = quiz_flag_file()
        if not qf.exists():
            failed.append("quiz_not_completed")
            _gate(GATE_QUIZ, False, "not taken")
        else:
            try:
                ts = datetime.fromisoformat(qf.read_text().strip())
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=UTC)
                age_days = (datetime.now(UTC) - ts).total_seconds() / 86_400
                if age_days > QUIZ_VALIDITY_DAYS:
                    failed.append(f"quiz_expired({age_days:.0f}d>30d)")
                    _gate(GATE_QUIZ, False, f"expired ({age_days:.0f} days ago)")
                else:
                    details["quiz_age_days"] = f"{age_days:.1f}"
                    _gate(GATE_QUIZ, True, f"{age_days:.0f} days ago")
            except Exception as e:  # noqa: BLE001
                failed.append(f"quiz_unreadable({e})")
                _gate(GATE_QUIZ, False, "unreadable")

        # 5. Kill flag (must be absent OR have an `until=` in the past).
        # Reads the canonical file AND the legacy CWD file. Shared with the
        # per-call re-check in `report_cached()` (P.91 review B2-19).
        kill_active, kill_detail, kill_why = _kill_flag_state()
        if kill_active:
            failed.append(kill_why or "kill_flag_active")
        elif kill_detail == "expired — ok to clear":
            details["kill_flag"] = "expired_ok_to_clear"
        _gate(GATE_KILL, not kill_active, kill_detail)

        # 7. P.100 P0.5 — the ENGINE's in-memory kill state. Order-time
        # only. A -5% FLATTEN now also writes a short-dated flag (gate 5),
        # but the in-memory state is what a drawdown kill and the
        # operator's KILL button set, and nothing else surfaced it here.
        engine_killed = False
        if self.engine_killed is not None:
            try:
                engine_killed = bool(await _maybe_await(self.engine_killed()))
            except Exception as e:  # noqa: BLE001 — fail CLOSED
                failed.append(f"engine_kill_check_err({type(e).__name__})")
                _gate(
                    GATE_ENGINE_KILL,
                    False,
                    f"kill state unreadable ({type(e).__name__})",
                )
                engine_killed = None  # type: ignore[assignment]
        if engine_killed is None:
            pass  # already gated above
        elif engine_killed:
            failed.append("engine_kill_switch_engaged")
            _gate(GATE_ENGINE_KILL, False, "kill switch engaged")
        else:
            details["engine_kill"] = "ok"
            _gate(GATE_ENGINE_KILL, True, "not engaged")

        # 6. Live account usable (most expensive — last)
        if self.account_check is not None:
            try:
                ok, why = await _maybe_await(self.account_check())
                if ok:
                    details["account"] = "ok"
                    _gate(GATE_ACCOUNT, True, why or "usable")
                else:
                    failed.append(f"account_check_failed({why})")
                    _gate(GATE_ACCOUNT, False, why or "not usable")
            except Exception as e:  # noqa: BLE001
                failed.append(f"account_check_err({type(e).__name__})")
                _gate(GATE_ACCOUNT, False, "account check error")
        else:
            failed.append("account_check_unavailable")
            _gate(GATE_ACCOUNT, False, "no account check wired")

        if failed:
            log.info("live_lock.denied", failed=failed)
        else:
            log.info("live_lock.granted", details=details)

        return LiveLockReport(
            unlocked=not failed, failed=failed, details=details, gates=gates
        )

    # ─────────────────────── flag file helpers ───────────────────────

    @staticmethod
    def write_unlock_flag() -> None:
        f = unlock_flag_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(et_today().isoformat())

    @staticmethod
    def write_kill_flag(
        *,
        until: datetime,
        tier: str | None = None,
        reason: str | None = None,
        loss_pct: float | None = None,
        mode: str | None = None,
    ) -> str:
        """Persist the kill flag. Returns "written" or "kept_stricter".

        P.45.AA — accepts optional metadata so the UI can surface WHY
        the flag was written (tier, triggering reason, loss percentage,
        write timestamp). The first line stays `until=ISO_DATETIME` for
        backwards compatibility with older parsers.

        P.91 review B2-23 — `mode` records WHICH MODE's breaker wrote the
        flag. The DEMO boot sweep clears stale PAPER-era flags (paper money,
        no lockout semantics) but must NEVER erase a flag written in LIVE:
        a real-money 24h/7d lockout that vanished after a DEMO relaunch
        would defeat the breaker.

        P.100 review C03 — a write NEVER shortens an active lockout and never
        downgrades a LIVE stamp. There is one flag file for every mode, and
        P.100 added the shortest-lived writer (the -5% FLATTEN tier, expiring
        at the next session open). Truncating the file let a later FLATTEN —
        on a new day, or in PAPER after a LIVE KILL_7D — replace a 7-day
        real-money lockout with a next-morning one. An existing flag that
        cannot be read or has no `until=` is kept as-is: fail closed.
        """
        if until.tzinfo is None:
            until = until.replace(tzinfo=UTC)
        new_mode = str(mode).upper() if mode else None
        existing = LiveTradingLock.read_kill_flag_meta()
        if existing and not existing.get("expired"):
            ex_until = None
            if isinstance(existing.get("until"), str):
                try:
                    ex_until = datetime.fromisoformat(existing["until"])
                    if ex_until.tzinfo is None:
                        ex_until = ex_until.replace(tzinfo=UTC)
                except Exception:  # noqa: BLE001
                    ex_until = None
            ex_mode = str(existing.get("mode") or "").upper() or None
            if ex_until is None:
                return "kept_stricter"
            if ex_until >= until:
                if new_mode == "LIVE" and ex_mode != "LIVE":
                    # Keep the stricter lock, but it now also guards LIVE.
                    until = ex_until
                    tier = existing.get("tier", tier)
                    reason = existing.get("reason", reason)
                    lp = existing.get("loss_pct", loss_pct)
                    loss_pct = lp if isinstance(lp, (int, float)) else loss_pct
                else:
                    return "kept_stricter"
            if ex_mode == "LIVE":
                new_mode = "LIVE"
        f = kill_flag_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        lines = [f"until={until.isoformat()}"]
        if tier is not None:
            lines.append(f"tier={tier}")
        if reason is not None:
            lines.append(f"reason={reason}")
        if loss_pct is not None:
            lines.append(f"loss_pct={loss_pct:.6f}")
        if new_mode:
            lines.append(f"mode={new_mode}")
        lines.append(f"written_at={datetime.now(UTC).isoformat()}")
        f.write_text("\n".join(lines))
        return "written"

    @staticmethod
    def clear_kill_flag() -> None:
        for kf in _kill_flag_candidates():
            try:
                if kf.exists():
                    kf.unlink()
            except Exception as e:  # noqa: BLE001
                log.warning("live_lock.kill_flag_unlink_err", path=str(kf), err=str(e))

    @staticmethod
    def read_kill_flag_meta() -> dict | None:
        """P.45.AA — parse the on-disk kill flag for UI consumption.

        Returns ``None`` when no flag exists (canonical OR legacy). Otherwise
        a dict with at minimum ``{"until": ISO, "expired": bool,
        "written_at_mtime": ISO, "raw": <full text>}`` plus any of
        ``tier``, ``reason``, ``loss_pct``, ``written_at`` the file carries.
        """
        target: Path | None = None
        for kf in _kill_flag_candidates():
            if kf.exists():
                target = kf
                break
        if target is None:
            return None
        try:
            raw = target.read_text()
            text = raw.strip()
        except Exception as e:  # noqa: BLE001
            return {"raw": "", "parse_error": str(e), "expired": False}

        meta: dict = {"raw": raw}
        try:
            mtime = datetime.fromtimestamp(target.stat().st_mtime, tz=UTC)
            meta["written_at_mtime"] = mtime.isoformat()
        except Exception:
            pass

        for line in text.splitlines():
            line = line.strip()
            if not line or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip()
            if not key:
                continue
            if key == "loss_pct":
                try:
                    meta[key] = float(value)
                except Exception:
                    meta[key] = value
            else:
                meta[key] = value

        until_iso = meta.get("until")
        if isinstance(until_iso, str):
            try:
                until = datetime.fromisoformat(until_iso)
                if until.tzinfo is None:
                    until = until.replace(tzinfo=UTC)
                meta["expired"] = datetime.now(UTC) >= until
            except Exception:
                meta["expired"] = False
        else:
            meta["expired"] = False
        return meta

    @staticmethod
    def write_quiz_completed() -> None:
        f = quiz_flag_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(datetime.now(UTC).isoformat())

    @staticmethod
    def clear_unlock_flag() -> None:
        f = unlock_flag_file()
        try:
            if f.exists():
                f.unlink()
        except Exception as e:  # noqa: BLE001
            log.warning("live_lock.unlock_flag_unlink_err", err=str(e))
