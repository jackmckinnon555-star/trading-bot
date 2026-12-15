"""P.105 — enabling LIVE is an in-app, per-machine act that survives upgrades.

The operator's requirement was already met in code; nothing tested that it
STAYS met, and three surfaces contradicted it. These pins cover:

  A. Durability — the persisted toggle is what gate 1 reads, the lock is
     never rebuilt by `soft_restart` (the recurring "soft_restart drops a
     long-lived object" bug class), and the installer deletes nothing under
     the per-user data folder.
  B. Honesty — the gate label and failure reason no longer name an
     environment variable as the way to enable real-money trading.
  C. Redirected state — a frozen build reading someone else's database must
     say so instead of presenting virgin gates as the truth.
  D. A fail-closed unreadable toggle is distinguishable from "off".
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from app import paths
from app.modules.executor import live_trading_lock as ltl
from app.modules.executor.live_trading_lock import (
    GATE_ENV,
    GATE_HINTS,
    GATE_LABELS,
    LiveTradingLock,
)

BACKEND = Path(__file__).resolve().parents[2]
REPO = BACKEND.parent


@pytest.fixture
def lock_paths(monkeypatch, tmp_path):
    monkeypatch.setattr(ltl, "DATA_DIR", tmp_path)
    monkeypatch.setattr(ltl, "KILL_FLAG", tmp_path / "kill.flag")
    monkeypatch.setattr(ltl, "UNLOCK_FLAG", tmp_path / "unlock.flag")
    monkeypatch.setattr(ltl, "QUIZ_FLAG", tmp_path / "quiz.flag")
    monkeypatch.delenv("LIVE_TRADING_ENABLED", raising=False)
    return tmp_path


def _gate(report, key: str):
    return next(g for g in report.gates if g.key == key)


class _Store:
    """The engine_state row gate 1 actually reads, with its real shape."""

    def __init__(self, value=None, raises: Exception | None = None):
        self.value = value
        self.raises = raises
        self.reads = 0

    async def get(self):
        self.reads += 1
        if self.raises is not None:
            raise self.raises
        v = self.value
        if isinstance(v, dict):
            return bool(v.get("enabled"))
        return bool(v)


# ───────────────────────── A — durability ─────────────────────────


@pytest.mark.asyncio
async def test_persisted_toggle_alone_passes_gate_one(lock_paths):
    """No env var, no other gate — the in-app toggle is sufficient."""
    store = _Store({"enabled": True, "at": "2026-09-22T00:00:00+00:00"})
    lock = LiveTradingLock(live_enabled=store.get)
    rep = await lock.is_unlocked()
    g = _gate(rep, GATE_ENV)
    assert g.passing is True
    assert g.detail == "in-app toggle"
    assert g.unreadable is False
    # And nothing in the blocker list mentions gate 1.
    assert not [f for f in rep.failed if "live_trading" in f or "env" in f]


@pytest.mark.asyncio
async def test_toggle_survives_re_evaluation_and_cache_invalidation(lock_paths):
    """The lock holds no copy of the answer: it re-reads the store every
    time. That is what makes the setting survive a mode switch — nothing in
    the lock can go stale, because nothing in the lock is remembered."""
    store = _Store({"enabled": True, "at": "2026-09-22T00:00:00+00:00"})
    lock = LiveTradingLock(live_enabled=store.get)

    assert _gate(await lock.report_cached(), GATE_ENV).passing is True
    first_reads = store.reads
    lock.invalidate()
    assert _gate(await lock.report_cached(), GATE_ENV).passing is True
    assert store.reads > first_reads

    # Flip it off in storage → the very next evaluation sees it.
    store.value = {"enabled": False, "at": "2026-09-22T01:00:00+00:00"}
    lock.invalidate()
    assert _gate(await lock.report_cached(), GATE_ENV).passing is False


def test_soft_restart_never_replaces_the_live_lock():
    """P.105 A — the recurring bug class: `soft_restart` rebuilds the stack
    and a long-lived object is silently dropped (P.61 conviction gate, P.68
    throttle, P.72.R breaker, P.79 lifecycle). If it ever assigned a fresh
    `live_lock`, a mode switch would rebuild gate 1 against a new closure
    and the operator's enabled LIVE could evaporate on a DEMO→PAPER flip.

    It must only ever READ the shared instance.
    """
    src = (BACKEND / "app" / "api" / "settings.py").read_text(encoding="utf-8")
    assigns = re.findall(r"^\s*(?:app\.)?state\.live_lock\s*=", src, re.M)
    assert assigns == [], f"soft_restart must not rebuild live_lock: {assigns}"
    # It does need to pass it along to the rebuilt executor.
    assert "live_lock=getattr(state, \"live_lock\", None)" in src


def test_installer_deletes_nothing_under_the_per_user_data_folder():
    """P.105 A — the upgrade-survival claim, pinned against the .iss.

    The toggle lives in `%LOCALAPPDATA%\\TRA\\TRA Trading`. The installer may
    delete things under `{app}` and sweep stray exe copies; it must never
    target the data folder. (`{localappdata}\\Programs\\TraTrading` is the
    INSTALL dir and is fair game — hence the narrow prefix.)
    """
    iss = (REPO / "installer" / "tra_trading.iss").read_text(encoding="utf-8")
    targets: list[str] = []
    for m in re.finditer(r"(?:DelTree|DeleteFile|RemoveDir)\s*\(([^;]*?)\)\s*;", iss):
        targets.append(m.group(1))
    for m in re.finditer(r"^\s*Type:\s*\w+;\s*Name:\s*\"([^\"]+)\"", iss, re.M):
        targets.append(m.group(1))
    assert targets, "expected to find delete targets to check"
    bad = [
        t
        for t in targets
        if re.search(r"\{localappdata\}\\TRA\b", t, re.I)
        or re.search(r"\{userappdata\}", t, re.I)
    ]
    assert bad == [], f"installer must not delete user state: {bad}"
    # And the deliberate preservation note is still there.
    assert "preserved on" in iss and "uninstall" in iss


# ───────────────────────── B — honest copy ─────────────────────────


def test_gate_one_label_does_not_name_an_environment_variable():
    label = GATE_LABELS[GATE_ENV]
    assert "LIVE_TRADING_ENABLED" not in label
    assert "in-app" in label.lower()


def test_gate_one_hint_leads_with_the_in_app_action():
    hint = GATE_HINTS[GATE_ENV]
    in_app = hint.lower().index("go live")
    # The env var may still be mentioned — it is a real headless escape
    # hatch — but never before the thing the operator should actually do.
    env_at = hint.find("LIVE_TRADING_ENABLED")
    assert env_at == -1 or env_at > in_app
    assert "survives" in hint or "stays on" in hint


@pytest.mark.asyncio
async def test_disabled_reason_is_true_to_what_happened(lock_paths):
    """The old reason string claimed an env var was not set to 1, on a
    machine where the operator had never touched one."""
    store = _Store({"enabled": False})
    lock = LiveTradingLock(live_enabled=store.get)
    rep = await lock.is_unlocked()
    assert "live_trading_not_enabled" in rep.failed
    assert not [f for f in rep.failed if "env_var" in f]
    assert _gate(rep, GATE_ENV).detail == "not enabled on this machine yet"


# ───────────────────────── D — unreadable ≠ off ─────────────────────────


@pytest.mark.asyncio
async def test_unreadable_toggle_fails_closed_but_says_so(lock_paths):
    store = _Store(raises=RuntimeError("database is locked"))
    seen: list[str] = []

    async def _on_err(err: str) -> None:
        seen.append(err)

    lock = LiveTradingLock(live_enabled=store.get, on_toggle_error=_on_err)
    rep = await lock.is_unlocked()
    g = _gate(rep, GATE_ENV)
    # Fail-closed posture is unchanged — that part must never soften.
    assert g.passing is False
    assert rep.unlocked is False
    # But it is NOT reported as the operator having turned it off.
    assert g.unreadable is True
    assert "could not be read" in (g.detail or "")
    assert "not" in (g.detail or "").lower() and "off" in (g.detail or "").lower()
    assert "live_trading_not_enabled" not in rep.failed
    assert seen == ["RuntimeError"]


@pytest.mark.asyncio
async def test_toggle_error_callback_can_never_break_the_gate(lock_paths):
    async def _boom(err: str) -> None:
        raise ValueError("audit sink exploded")

    lock = LiveTradingLock(
        live_enabled=_Store(raises=RuntimeError("x")).get, on_toggle_error=_boom
    )
    rep = await lock.is_unlocked()  # must not raise
    assert _gate(rep, GATE_ENV).passing is False


def test_fail_closed_report_marks_every_gate_unreadable():
    rep = LiveTradingLock._fail_closed_report("lock_evaluate_error(X)")
    assert rep.unlocked is False
    assert all(g.unreadable for g in rep.gates)
    assert all(not g.passing for g in rep.gates)


def test_gate_wire_shape_carries_unreadable():
    rep = LiveTradingLock._fail_closed_report("boom")
    d = rep.gates[0].as_dict()
    assert d["unreadable"] is True
    # The pre-P.105 keys are all still there — the panel reads them.
    for k in ("key", "label", "passing", "hint", "required_for_connect", "detail"):
        assert k in d


# ───────────────────────── C — redirected state ─────────────────────────


def test_no_redirect_note_when_nothing_is_redirected(monkeypatch):
    monkeypatch.setattr(paths, "_is_frozen", lambda: True)
    monkeypatch.delenv("TRA_DATA_DIR", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert paths.redirected_state_env() == []
    assert paths.state_redirect_note() is None


def test_source_checkouts_are_not_the_audience(monkeypatch, tmp_path):
    """Dev + tests set these constantly; only a FROZEN build is warned."""
    monkeypatch.setattr(paths, "_is_frozen", lambda: False)
    monkeypatch.setenv("TRA_DATA_DIR", str(tmp_path))
    assert paths.redirected_state_env() == ["TRA_DATA_DIR"]
    assert paths.state_redirect_note() is None


def test_frozen_build_with_redirected_data_dir_is_warned(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "_is_frozen", lambda: True)
    monkeypatch.setenv("TRA_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    note = paths.state_redirect_note()
    assert note and "TRA_DATA_DIR" in note
    assert "LIVE toggle" in note
    assert "is set" in note and "Unset it" in note  # singular reads correctly


def test_redirect_note_reads_correctly_with_both_vars(monkeypatch, tmp_path):
    """The launch-verify sets BOTH, and the first build said
    '...and DATABASE_URL is set'."""
    monkeypatch.setattr(paths, "_is_frozen", lambda: True)
    monkeypatch.setenv("TRA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv(
        "DATABASE_URL", f"sqlite+aiosqlite:///{(tmp_path / 'x.db').as_posix()}"
    )
    note = paths.state_redirect_note()
    assert note and "TRA_DATA_DIR and DATABASE_URL are set" in note
    assert "Unset them" in note


def test_frozen_build_with_redirected_database_is_warned(monkeypatch, tmp_path):
    """The one the P.99 guard lets through: it returns early for frozen
    builds, so the installed app accepts a foreign DATABASE_URL silently."""
    monkeypatch.setattr(paths, "_is_frozen", lambda: True)
    monkeypatch.delenv("TRA_DATA_DIR", raising=False)
    monkeypatch.setenv(
        "DATABASE_URL", f"sqlite+aiosqlite:///{(tmp_path / 'scratch.db').as_posix()}"
    )
    # The guard itself does NOT refuse this for a frozen build — that early
    # return is exactly why the installed app accepts the redirect in
    # silence. (The pytest branch fires first in-process, so stand it down
    # to observe the frozen path the real app takes.)
    monkeypatch.setattr(paths, "_running_under_pytest", lambda: False)
    paths.check_data_dir_isolation()
    assert paths.redirected_state_env() == ["DATABASE_URL"]
    note = paths.state_redirect_note()
    assert note and "DATABASE_URL" in note
    assert "database" in note


def test_boot_surfaces_the_redirect_instead_of_accepting_it_silently():
    """P.105 C — structural pin on the lifespan wiring.

    The signal is only useful if the boot actually raises it: the whole
    defect is that a frozen build accepts the redirect in SILENCE. A full
    lifespan boot is far too expensive to run for twenty lines, so pin that
    the three pieces are present and wired to the right names.
    """
    src = (BACKEND / "app" / "lifespan.py").read_text(encoding="utf-8")
    assert "paths.state_redirect_note()" in src
    assert "app.state.state_redirect_note = " in src
    assert 'action="STATE_REDIRECTED"' in src
    # Never refuse the boot over it — cloud/headless deploys set these.
    assert "raise" not in src[src.index("5.5b. P.105 C") : src.index("5.6. P.91")]


# ───────────── D — the wiring that makes the revert loud ─────────────


@pytest.mark.asyncio
async def test_build_live_lock_audits_an_unreadable_toggle_once(monkeypatch, tmp_path):
    """The lock reports the error; `build_live_lock` is what turns it into an
    audit row + an app.state signal, rate-limited so a sustained DB fault
    cannot write one row per order attempt."""
    from types import SimpleNamespace

    from app import lifespan as lifespan_mod

    monkeypatch.setattr(ltl, "DATA_DIR", tmp_path)
    monkeypatch.setattr(ltl, "KILL_FLAG", tmp_path / "kill.flag")
    monkeypatch.setattr(ltl, "UNLOCK_FLAG", tmp_path / "unlock.flag")
    monkeypatch.setattr(ltl, "QUIZ_FLAG", tmp_path / "quiz.flag")
    monkeypatch.delenv("LIVE_TRADING_ENABLED", raising=False)

    rows: list[dict] = []

    class _Audit:
        async def record(self, **kw):
            rows.append(kw)

    class _Repo:
        async def get(self, key):
            raise RuntimeError("database is locked")

    app = SimpleNamespace(
        state=SimpleNamespace(
            settings=SimpleNamespace(live_trading_enabled=False, mode="LIVE"),
            audit_logger=_Audit(),
        )
    )
    lock = lifespan_mod.build_live_lock(app, _Repo())

    rep = await lock.is_unlocked()
    g = _gate(rep, GATE_ENV)
    assert g.passing is False and g.unreadable is True
    assert app.state.live_toggle_unreadable["err"] == "RuntimeError"
    assert [r["action"] for r in rows] == ["LIVE_TRADING_TOGGLE_UNREADABLE"]
    assert "has not been changed" not in str(rows[0])  # the note is server-side wording
    assert "not the operator" in rows[0]["payload"]["note"]

    # Evaluated again immediately (every LIVE submit does) — no second row.
    await lock.is_unlocked()
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_first_toggle_error_is_audited_on_a_freshly_booted_machine(
    monkeypatch, tmp_path
):
    """P.105 review — the rate limiter seeded its slot with 0.0 and compared
    it against `time.monotonic()`, which counts from SYSTEM boot. On a
    machine up for less than the interval the FIRST occurrence was dropped
    and no window was ever started — and that is precisely the auto-start-
    at-login case, where a cold-boot `database is locked` is most likely.
    The one event the audit exists to record was the one it lost."""
    from types import SimpleNamespace

    from app import lifespan as lifespan_mod

    monkeypatch.setattr(ltl, "DATA_DIR", tmp_path)
    monkeypatch.setattr(ltl, "KILL_FLAG", tmp_path / "kill.flag")
    monkeypatch.setattr(ltl, "UNLOCK_FLAG", tmp_path / "unlock.flag")
    monkeypatch.setattr(ltl, "QUIZ_FLAG", tmp_path / "quiz.flag")
    monkeypatch.delenv("LIVE_TRADING_ENABLED", raising=False)
    # 100 seconds of machine uptime — well inside the 600 s interval.
    monkeypatch.setattr(lifespan_mod.time, "monotonic", lambda: 100.0)

    rows: list[dict] = []

    class _Audit:
        async def record(self, **kw):
            rows.append(kw)

    class _Repo:
        async def get(self, key):
            raise RuntimeError("database is locked")

    app = SimpleNamespace(
        state=SimpleNamespace(
            settings=SimpleNamespace(live_trading_enabled=False, mode="LIVE"),
            audit_logger=_Audit(),
        )
    )
    lock = lifespan_mod.build_live_lock(app, _Repo())
    await lock.is_unlocked()
    assert [r["action"] for r in rows] == ["LIVE_TRADING_TOGGLE_UNREADABLE"]


@pytest.mark.asyncio
async def test_toggle_unreadable_flag_clears_when_the_read_recovers(
    monkeypatch, tmp_path
):
    """P.105 review — the flag drives a present-tense red alert ("real-money
    orders are refused"). Latched, one transient fault pinned it next to a
    GREEN gate row for the rest of the process: the panel contradicting
    itself, on the go-live surface."""
    from types import SimpleNamespace

    from app import lifespan as lifespan_mod

    monkeypatch.setattr(ltl, "DATA_DIR", tmp_path)
    monkeypatch.setattr(ltl, "KILL_FLAG", tmp_path / "kill.flag")
    monkeypatch.setattr(ltl, "UNLOCK_FLAG", tmp_path / "unlock.flag")
    monkeypatch.setattr(ltl, "QUIZ_FLAG", tmp_path / "quiz.flag")
    monkeypatch.delenv("LIVE_TRADING_ENABLED", raising=False)

    state = {"broken": True}

    class _Repo:
        async def get(self, key):
            if state["broken"]:
                raise RuntimeError("database is locked")
            return {"enabled": True, "at": "2026-09-22T00:00:00+00:00"}

    app = SimpleNamespace(
        state=SimpleNamespace(
            settings=SimpleNamespace(live_trading_enabled=False, mode="LIVE"),
            audit_logger=None,
        )
    )
    lock = lifespan_mod.build_live_lock(app, _Repo())

    rep = await lock.is_unlocked()
    assert _gate(rep, GATE_ENV).unreadable is True
    assert app.state.live_toggle_unreadable is not None

    state["broken"] = False
    rep = await lock.is_unlocked()
    g = _gate(rep, GATE_ENV)
    assert g.passing is True and g.unreadable is False
    assert app.state.live_toggle_unreadable is None


@pytest.mark.asyncio
async def test_settings_enabled_no_longer_bypasses_the_fail_closed_read(
    monkeypatch, tmp_path
):
    """Splitting the out-of-app signal out of `_live_enabled` closed an
    accidental bypass of P.95 A5: `settings.live_trading_enabled` used to
    short-circuit BEFORE the database read, so with it set a storage error
    never raised and gate 1 passed. A DB fault here is the same class that
    affects the LIVE daily counters and the persisted limits, so it must
    refuse orders for the seconds until it recovers — in every mode of
    enabling."""
    from types import SimpleNamespace

    from app import lifespan as lifespan_mod

    monkeypatch.setattr(ltl, "DATA_DIR", tmp_path)
    monkeypatch.setattr(ltl, "KILL_FLAG", tmp_path / "kill.flag")
    monkeypatch.setattr(ltl, "UNLOCK_FLAG", tmp_path / "unlock.flag")
    monkeypatch.setattr(ltl, "QUIZ_FLAG", tmp_path / "quiz.flag")
    monkeypatch.delenv("LIVE_TRADING_ENABLED", raising=False)

    class _Repo:
        async def get(self, key):
            raise RuntimeError("database is locked")

    app = SimpleNamespace(
        state=SimpleNamespace(
            # enabled out-of-app, AND the store is unreadable
            settings=SimpleNamespace(live_trading_enabled=True, mode="LIVE"),
            audit_logger=None,
        )
    )
    lock = lifespan_mod.build_live_lock(app, _Repo())
    rep = await lock.is_unlocked()
    g = _gate(rep, GATE_ENV)
    assert g.passing is False and g.unreadable is True
    assert rep.unlocked is False


@pytest.mark.asyncio
async def test_an_out_of_app_enable_is_not_credited_to_the_in_app_toggle(lock_paths):
    """P.105 review (critic) — `settings.live_trading_enabled` is a pydantic
    field, so `LIVE_TRADING_ENABLED=true` or a `.env` entry sets it while the
    lock's own `os.getenv(...) == "1"` check does not match. It used to be
    OR'd into the toggle reader, so the gate said "in-app toggle" and the
    panel offered a Turn-off button that could not turn it off."""
    store = _Store({"enabled": False})
    lock = LiveTradingLock(live_enabled=store.get, env_override=lambda: True)
    rep = await lock.is_unlocked()
    g = _gate(rep, GATE_ENV)
    assert g.passing is True
    assert g.source == "env"
    assert "outside the app" in (g.detail or "")

    # The in-app toggle, when it IS the reason, keeps its own attribution.
    store.value = {"enabled": True}
    g2 = _gate(await LiveTradingLock(live_enabled=store.get).is_unlocked(), GATE_ENV)
    assert g2.source == "toggle" and g2.detail == "in-app toggle"


@pytest.mark.asyncio
async def test_env_override_failure_never_opens_the_gate(lock_paths):
    """It is an ENABLING signal, so a failure to read it must mean 'not
    enabled that way' — never an exception that escapes, and never a pass."""
    def _boom() -> bool:
        raise RuntimeError("settings unreadable")

    store = _Store({"enabled": False})
    lock = LiveTradingLock(live_enabled=store.get, env_override=_boom)
    rep = await lock.is_unlocked()
    assert _gate(rep, GATE_ENV).passing is False
    assert "live_trading_not_enabled" in rep.failed


def test_start_drops_the_caches_that_hold_gate_seven_red():
    """P.105 review — /api/control/start clears the kill, which is LIVE gate
    7. Every other gate-changing action drops the lock's report cache and the
    readiness memo; this one did not, so the new panel button looked broken
    for up to 30 s."""
    src = (BACKEND / "app" / "api" / "control.py").read_text(encoding="utf-8")
    start = src[src.index('@router.post("/start")'):]
    end = start.find('@router.post(', 10)
    start = start[: end if end > 0 else len(start)]
    assert "live_lock" in start and ".invalidate()" in start
    assert "invalidate_cache" in start


def test_an_unreadable_toggle_refusal_is_recorded_as_such():
    """P.105 review (critic) — `order_blockers()` returns gate LABELS, so a
    LIVE order refused because the toggle could not be READ was recorded as
    'LIVE trading enabled (in-app toggle)' — indistinguishable from the
    operator never having enabled it. The refusal itself is unchanged."""
    src = (BACKEND / "app" / "modules" / "executor" / "paper.py").read_text(
        encoding="utf-8"
    )
    assert '"live_enabled_check_err("' in src


def test_database_url_pointing_at_the_default_db_is_not_a_redirect(monkeypatch):
    monkeypatch.setattr(paths, "_is_frozen", lambda: True)
    monkeypatch.delenv("TRA_DATA_DIR", raising=False)
    default = paths._platform_data_dir() / "data" / "trading.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{default.as_posix()}")
    assert paths.redirected_state_env() == []
    assert paths.state_redirect_note() is None
