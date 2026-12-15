"""P.46.B.5 — Unit tests for LiveTradingLock (P.45.AA additions).

Covers the P.45.AA additions specifically:
  - `read_kill_flag_meta` with multi-line format
  - `read_kill_flag_meta` with legacy single-line format
  - `read_kill_flag_meta` returns None when no flag
  - `clear_kill_flag` idempotent
  - `write_kill_flag` round-trips with optional metadata
  - `is_unlocked` parses both legacy + multi-line `until=` lines
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.modules.executor.live_trading_lock import LiveTradingLock


@pytest.fixture
def patched_paths(monkeypatch, tmp_path):
    """Repoint flag files at tmp_path for each test."""
    import app.modules.executor.live_trading_lock as ltl
    monkeypatch.setattr(ltl, "DATA_DIR", tmp_path)
    monkeypatch.setattr(ltl, "KILL_FLAG", tmp_path / "kill.flag")
    monkeypatch.setattr(ltl, "UNLOCK_FLAG", tmp_path / "unlock.flag")
    monkeypatch.setattr(ltl, "QUIZ_FLAG", tmp_path / "quiz.flag")
    return tmp_path


# ─────────────────────────── read_kill_flag_meta ───────────────────────────


def test_read_meta_returns_none_when_no_flag(patched_paths):
    assert LiveTradingLock.read_kill_flag_meta() is None


def test_read_meta_parses_multi_line_format(patched_paths):
    until = datetime.now(UTC) + timedelta(days=5)
    LiveTradingLock.write_kill_flag(
        until=until,
        tier="KILL_7D",
        reason="DAILY_LOSS_10PCT_7D",
        loss_pct=-0.103,
    )
    meta = LiveTradingLock.read_kill_flag_meta()
    assert meta is not None
    assert meta["until"].startswith(until.isoformat()[:19])
    assert meta["tier"] == "KILL_7D"
    assert meta["reason"] == "DAILY_LOSS_10PCT_7D"
    assert abs(meta["loss_pct"] - (-0.103)) < 1e-6
    assert meta["expired"] is False
    assert "written_at" in meta  # written_at line carries timestamp


def test_read_meta_parses_legacy_single_line(patched_paths):
    """Pre-P.45.AA wrote `until=ISO` only. Parser must still work."""
    import app.modules.executor.live_trading_lock as ltl
    iso = (datetime.now(UTC) + timedelta(days=3)).isoformat()
    ltl.KILL_FLAG.write_text(f"until={iso}")
    meta = LiveTradingLock.read_kill_flag_meta()
    assert meta is not None
    assert meta["until"] == iso
    assert meta["expired"] is False
    assert "tier" not in meta  # legacy file has no tier


def test_read_meta_flags_expired(patched_paths):
    past = datetime.now(UTC) - timedelta(days=1)
    LiveTradingLock.write_kill_flag(until=past, tier="KILL_24H")
    meta = LiveTradingLock.read_kill_flag_meta()
    assert meta is not None
    assert meta["expired"] is True


# ─────────────────────────── clear_kill_flag ───────────────────────────


def test_clear_kill_flag_removes_file(patched_paths):
    until = datetime.now(UTC) + timedelta(days=5)
    LiveTradingLock.write_kill_flag(until=until, tier="KILL_7D")
    import app.modules.executor.live_trading_lock as ltl
    assert ltl.KILL_FLAG.exists()
    LiveTradingLock.clear_kill_flag()
    assert not ltl.KILL_FLAG.exists()


def test_clear_kill_flag_idempotent_when_no_flag(patched_paths):
    """Clearing when no flag exists must NOT raise."""
    LiveTradingLock.clear_kill_flag()  # no-op
    LiveTradingLock.clear_kill_flag()  # also no-op
    # No assertion needed — successful call IS the assertion.


# ─────────────────────────── write_kill_flag ───────────────────────────


def test_write_with_optional_metadata_round_trips(patched_paths):
    """All optional metadata fields must round-trip through read."""
    until = datetime.now(UTC) + timedelta(hours=24)
    LiveTradingLock.write_kill_flag(
        until=until,
        tier="KILL_24H",
        reason="DAILY_LOSS_7PCT_24H",
        loss_pct=-0.072,
    )
    meta = LiveTradingLock.read_kill_flag_meta()
    assert meta["tier"] == "KILL_24H"
    assert meta["reason"] == "DAILY_LOSS_7PCT_24H"
    assert abs(meta["loss_pct"] - (-0.072)) < 1e-6


def test_write_without_optional_metadata(patched_paths):
    """When optional metadata is omitted, file still parseable."""
    until = datetime.now(UTC) + timedelta(days=7)
    LiveTradingLock.write_kill_flag(until=until)
    meta = LiveTradingLock.read_kill_flag_meta()
    assert meta is not None
    # `until` always present; `tier`/`reason`/`loss_pct` absent.
    assert meta["until"].startswith(until.isoformat()[:19])
    assert "tier" not in meta
    assert "reason" not in meta


# ─────────────────────────── is_unlocked + multi-line flag ───────────────────────────


@pytest.mark.asyncio
async def test_is_unlocked_parses_multi_line_flag(patched_paths, monkeypatch):
    """The is_unlocked 6-check must recognise the new multi-line
    kill_flag format — otherwise the operator's flag fails the gate
    in a way the legacy parser doesn't expect."""
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "0")
    LiveTradingLock.write_kill_flag(
        until=datetime.now(UTC) + timedelta(days=5),
        tier="KILL_7D",
        reason="DAILY_LOSS_10PCT_7D",
        loss_pct=-0.10,
    )
    lock = LiveTradingLock()
    report = await lock.is_unlocked()
    # The kill_flag check must contribute a "kill_flag_active_until(...)"
    # entry to `failed` — proving the parser saw the until line.
    assert any(
        f.startswith("kill_flag_active_until(") for f in report.failed
    )


@pytest.mark.asyncio
async def test_is_unlocked_parses_legacy_single_line(patched_paths, monkeypatch):
    """Regression guard — legacy single-line `until=ISO` must still
    register as an active flag."""
    import app.modules.executor.live_trading_lock as ltl
    iso = (datetime.now(UTC) + timedelta(days=2)).isoformat()
    ltl.KILL_FLAG.write_text(f"until={iso}")
    lock = LiveTradingLock()
    report = await lock.is_unlocked()
    assert any(
        f.startswith("kill_flag_active_until(") for f in report.failed
    )


# ─────────────────────────── P.91 — six-gate semantics ───────────────────────────


def _all_pass_env(monkeypatch):
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "1")
    LiveTradingLock.write_unlock_flag()
    LiveTradingLock.write_quiz_completed()


def _gate(report, key):
    return next(g for g in report.gates if g.key == key)


@pytest.mark.asyncio
async def test_all_gates_pass_with_real_callables(patched_paths, monkeypatch):
    _all_pass_env(monkeypatch)
    lock = LiveTradingLock(
        key_verified=lambda: {"at": "2026-08-17T00:00:00+00:00", "key_last4": "ABCD"},
        account_check=lambda: (True, "ACTIVE · equity $21,000"),
    )
    report = await lock.is_unlocked()
    assert report.unlocked is True
    assert report.connect_ready is True
    assert report.orders_ready is True
    # P.100 P0.5 — "engine_kill" is gate 7 (order-time only). It sits
    # beside the kill FILE because it answers the same question about the
    # in-memory state the breaker and the KILL button set.
    assert [g.key for g in report.gates] == [
        "env", "key", "unlock_flag", "quiz", "kill_flag", "engine_kill",
        "account",
    ]
    assert all(g.passing for g in report.gates)


@pytest.mark.asyncio
async def test_armed_today_is_order_gate_not_connect_gate(patched_paths, monkeypatch):
    """Gate 3 (armed for today) is NOT required to CONNECT — it is required
    for every real-money ORDER."""
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "1")
    LiveTradingLock.write_quiz_completed()  # no unlock flag written
    lock = LiveTradingLock(
        key_verified=lambda: {"at": "x", "key_last4": "ABCD"},
        account_check=lambda: (True, "ok"),
    )
    report = await lock.is_unlocked()
    assert report.unlocked is False
    assert report.connect_ready is True
    assert report.connect_blockers() == []
    assert report.order_blockers() == ["Armed for today"]
    assert _gate(report, "unlock_flag").required_for_connect is False


@pytest.mark.asyncio
async def test_persisted_toggle_satisfies_gate_one_without_env(patched_paths, monkeypatch):
    monkeypatch.delenv("LIVE_TRADING_ENABLED", raising=False)
    LiveTradingLock.write_unlock_flag()
    LiveTradingLock.write_quiz_completed()

    async def _toggle():
        return True

    lock = LiveTradingLock(
        live_enabled=_toggle,
        key_verified=lambda: {"at": "x", "key_last4": "ABCD"},
        account_check=lambda: (True, "ok"),
    )
    report = await lock.is_unlocked()
    assert _gate(report, "env").passing is True
    assert _gate(report, "env").detail == "in-app toggle"


@pytest.mark.asyncio
async def test_unverified_key_fails_gate_two(patched_paths, monkeypatch):
    _all_pass_env(monkeypatch)
    lock = LiveTradingLock(
        key_verified=lambda: None,  # no key / not verified / last4 mismatch
        account_check=lambda: (True, "ok"),
    )
    report = await lock.is_unlocked()
    assert _gate(report, "key").passing is False
    assert "live_key_not_verified" in report.failed
    assert "LIVE account key saved + verified" in report.connect_blockers()


@pytest.mark.asyncio
async def test_account_check_failure_and_absence_fail_gate_six(patched_paths, monkeypatch):
    _all_pass_env(monkeypatch)
    lock = LiveTradingLock(
        key_verified=lambda: {"at": "x", "key_last4": "ABCD"},
        account_check=lambda: (False, "account BLOCKED by the broker"),
    )
    report = await lock.is_unlocked()
    assert _gate(report, "account").passing is False
    assert _gate(report, "account").detail == "account BLOCKED by the broker"
    # No account_check wired at all → honest failure, never a pass.
    lock2 = LiveTradingLock(key_verified=lambda: {"at": "x", "key_last4": "ABCD"})
    report2 = await lock2.is_unlocked()
    assert _gate(report2, "account").passing is False
    assert "account_check_unavailable" in report2.failed


@pytest.mark.asyncio
async def test_callable_exception_fails_that_gate_closed(patched_paths, monkeypatch):
    _all_pass_env(monkeypatch)

    async def _boom():
        raise RuntimeError("keychain exploded")

    lock = LiveTradingLock(key_verified=_boom, account_check=lambda: (True, "ok"))
    report = await lock.is_unlocked()
    assert _gate(report, "key").passing is False
    assert any(f.startswith("live_key_check_err(") for f in report.failed)


@pytest.mark.asyncio
async def test_report_cached_reuses_within_ttl_and_fails_closed_on_error(
    patched_paths, monkeypatch
):
    _all_pass_env(monkeypatch)
    calls = {"n": 0}

    def _acct():
        calls["n"] += 1
        return (True, "ok")

    lock = LiveTradingLock(
        key_verified=lambda: {"at": "x", "key_last4": "ABCD"},
        account_check=_acct,
        cache_ttl_s=30.0,
    )
    r1 = await lock.report_cached()
    r2 = await lock.report_cached()
    assert r1 is r2 and calls["n"] == 1
    lock.invalidate()
    r3 = await lock.report_cached()
    assert r3 is not r1 and calls["n"] == 2
    # A blown-up evaluation yields a report with EVERY gate failing.
    monkeypatch.setattr(lock, "is_unlocked", _raise_async)
    lock.invalidate()
    r4 = await lock.report_cached()
    assert r4.unlocked is False
    assert all(not g.passing for g in r4.gates)
    assert any(f.startswith("lock_evaluate_error(") for f in r4.failed)


async def _raise_async():
    raise RuntimeError("evaluate exploded")


def test_flag_files_default_to_user_data_dir(monkeypatch, tmp_path):
    """P.91 — with no module override the flag files resolve under
    `paths.user_data_dir()` (which honors TRA_DATA_DIR), NOT the process
    CWD `data/` dir the packaged app used to read."""
    import app.modules.executor.live_trading_lock as ltl
    from app import paths

    monkeypatch.setattr(ltl, "KILL_FLAG", None)
    monkeypatch.setattr(ltl, "UNLOCK_FLAG", None)
    monkeypatch.setattr(ltl, "QUIZ_FLAG", None)
    monkeypatch.setenv("TRA_DATA_DIR", str(tmp_path / "ud"))
    assert ltl.kill_flag_file() == paths.kill_flag_path()
    assert str(ltl.kill_flag_file()).startswith(str(tmp_path / "ud"))
    LiveTradingLock.write_unlock_flag()
    assert (paths.unlock_flag_path()).exists()


def test_legacy_cwd_kill_flag_is_honored_and_migrated_once(monkeypatch, tmp_path):
    import app.modules.executor.live_trading_lock as ltl

    monkeypatch.setattr(ltl, "KILL_FLAG", None)
    monkeypatch.setenv("TRA_DATA_DIR", str(tmp_path / "ud"))
    monkeypatch.chdir(tmp_path)
    legacy = tmp_path / "data" / "live_trading_kill.flag"
    legacy.parent.mkdir(parents=True)
    until = (datetime.now(UTC) + timedelta(days=3)).isoformat()
    legacy.write_text(f"until={until}\ntier=KILL_7D")
    # Reads see the legacy file even before migration.
    meta = LiveTradingLock.read_kill_flag_meta()
    assert meta is not None and meta.get("tier") == "KILL_7D"
    # Migration copies it into the canonical location, once.
    assert ltl.migrate_legacy_kill_flag() is True
    assert ltl.kill_flag_file().exists()
    assert ltl.migrate_legacy_kill_flag() is False  # idempotent
    # Clearing removes BOTH.
    LiveTradingLock.clear_kill_flag()
    assert not ltl.kill_flag_file().exists()
    assert not legacy.exists()


# ─────────────── P.91 review B2-19/B2-20/B2-23/B2-08 — cache + flag hardening ───────────────


@pytest.mark.asyncio
async def test_kill_flag_written_behind_a_cached_unlocked_report_binds_on_the_next_call(
    patched_paths, monkeypatch
):
    """B2-19 — the DailyLossBreaker writes the kill flag through the STATIC
    helper and cannot invalidate the shared instance; a cached "unlocked"
    report must NOT ride past a fresh KILL for up to cache_ttl_s."""
    _all_pass_env(monkeypatch)
    calls = {"n": 0}

    def _acct():
        calls["n"] += 1
        return (True, "ok")

    lock = LiveTradingLock(
        key_verified=lambda: {"at": "x", "key_last4": "ABCD"},
        account_check=_acct, cache_ttl_s=300.0,
    )
    r1 = await lock.report_cached()
    assert r1.unlocked is True and calls["n"] == 1
    # The breaker fires — static write, NO invalidate() on the instance.
    LiveTradingLock.write_kill_flag(
        until=datetime.now(UTC) + timedelta(hours=24), tier="KILL_24H",
        reason="daily_loss", loss_pct=-0.071, mode="LIVE",
    )
    r2 = await lock.report_cached()
    assert r2.unlocked is False, "cached unlocked report served past a fresh kill flag"
    assert _gate(r2, "kill_flag").passing is False
    assert calls["n"] == 2  # re-evaluated, not served from cache
    # …and stays blocked while the flag is present (cache honored, kill gate failing).
    r3 = await lock.report_cached()
    assert r3 is r2 and calls["n"] == 2


@pytest.mark.asyncio
async def test_expired_kill_flag_does_not_bust_the_cache(patched_paths, monkeypatch):
    _all_pass_env(monkeypatch)
    lock = LiveTradingLock(
        key_verified=lambda: {"at": "x", "key_last4": "ABCD"},
        account_check=lambda: (True, "ok"), cache_ttl_s=300.0,
    )
    r1 = await lock.report_cached()
    LiveTradingLock.write_kill_flag(until=datetime.now(UTC) - timedelta(minutes=1))
    r2 = await lock.report_cached()
    assert r2 is r1  # an EXPIRED flag is not active → cache stands


@pytest.mark.asyncio
async def test_invalidate_during_in_flight_evaluation_wins(patched_paths, monkeypatch):
    """B2-20 — a disarm/toggle-off/kill-clear that lands WHILE gate 6 is
    awaiting must not be overwritten by that evaluation's stale result,
    and the caller must not be handed the pre-invalidate report either."""
    import asyncio

    _all_pass_env(monkeypatch)
    lock_ref: dict = {}
    seen: list[bool] = []

    async def _acct():
        # First evaluation: the operator disarms mid-flight.
        if not seen:
            seen.append(True)
            import app.modules.executor.live_trading_lock as ltl
            ltl.UNLOCK_FLAG.unlink()          # disarm
            lock_ref["lock"].invalidate()     # the API's invalidate()
            await asyncio.sleep(0)
        return (True, "ok")

    lock = LiveTradingLock(
        key_verified=lambda: {"at": "x", "key_last4": "ABCD"},
        account_check=_acct, cache_ttl_s=300.0,
    )
    lock_ref["lock"] = lock
    # NOTE: the flag was read (armed) BEFORE the account gate ran, so the
    # in-flight evaluation would say unlocked=True — it must be discarded.
    rep = await lock.report_cached()
    assert rep.unlocked is False
    assert _gate(rep, "unlock_flag").passing is False
    # A second call sees the same (post-disarm) truth from the cache.
    rep2 = await lock.report_cached()
    assert rep2.unlocked is False


@pytest.mark.asyncio
async def test_repeated_mid_flight_invalidation_fails_closed(patched_paths, monkeypatch):
    _all_pass_env(monkeypatch)
    lock_ref: dict = {}

    async def _acct():
        lock_ref["lock"].invalidate()   # churn on EVERY evaluation
        return (True, "ok")

    lock = LiveTradingLock(
        key_verified=lambda: {"at": "x", "key_last4": "ABCD"},
        account_check=_acct, cache_ttl_s=300.0,
    )
    lock_ref["lock"] = lock
    rep = await lock.report_cached()
    assert rep.unlocked is False
    assert "lock_state_changed_mid_evaluation" in rep.failed
    assert lock._cached is None  # nothing stale was stored


def test_write_kill_flag_records_mode_and_meta_surfaces_it(patched_paths):
    """B2-23 — the writer stamps `mode=`; read_kill_flag_meta() exposes it."""
    LiveTradingLock.write_kill_flag(
        until=datetime.now(UTC) + timedelta(days=7), tier="KILL_7D",
        reason="daily_loss", loss_pct=-0.103, mode="live",
    )
    meta = LiveTradingLock.read_kill_flag_meta()
    assert meta is not None and meta["mode"] == "LIVE" and meta["tier"] == "KILL_7D"
    # P.100 review C03 — a shorter write over that active 7-day LIVE lockout
    # is refused: the stricter flag, and its LIVE stamp, stay in force.
    assert LiveTradingLock.write_kill_flag(
        until=datetime.now(UTC) + timedelta(days=1)
    ) == "kept_stricter"
    kept = LiveTradingLock.read_kill_flag_meta()
    assert kept["tier"] == "KILL_7D" and kept["mode"] == "LIVE"
    # Without a mode (pre-P.91 writers) the key is simply absent.
    LiveTradingLock.clear_kill_flag()
    LiveTradingLock.write_kill_flag(until=datetime.now(UTC) + timedelta(days=1))
    meta2 = LiveTradingLock.read_kill_flag_meta()
    assert meta2 is not None and "mode" not in meta2


def test_pinned_kill_flag_seam_ignores_the_legacy_cwd_file(monkeypatch, tmp_path):
    """B2-08 — with the KILL_FLAG test seam pinned, a stray CWD-relative
    legacy `data/live_trading_kill.flag` must not leak into the evaluation."""
    import app.modules.executor.live_trading_lock as ltl

    monkeypatch.chdir(tmp_path)
    legacy = tmp_path / "data" / "live_trading_kill.flag"
    legacy.parent.mkdir(parents=True)
    legacy.write_text(f"until={(datetime.now(UTC) + timedelta(days=1)).isoformat()}")
    monkeypatch.setattr(ltl, "KILL_FLAG", tmp_path / "isolated" / "kill.flag")
    active, _detail, _why = ltl._kill_flag_state()
    assert active is False, "legacy CWD flag leaked into a pinned test seam"
    # Production (seam None) still honors the legacy file.
    monkeypatch.setattr(ltl, "KILL_FLAG", None)
    monkeypatch.setattr(ltl, "DATA_DIR", tmp_path / "userdata")
    monkeypatch.setattr(
        ltl, "kill_flag_file", lambda: tmp_path / "userdata" / "kill.flag"
    )
    active2, _d2, why2 = ltl._kill_flag_state()
    assert active2 is True and why2 and why2.startswith("kill_flag_active_until(")


# ═════════════ P.96 review fixes ═════════════


def test_empty_gate_list_is_never_ready():
    """P.96 — `all()` over an empty gate list is vacuously True, so a
    degenerate zero-gate report used to answer `connect_ready=True`
    (→ `can_live: true`). Unreachable through `is_unlocked()` /
    `_fail_closed_report` (both always emit 6 gates), but the dataclass
    itself must hold the invariant: no evidence → refuse."""
    from app.modules.executor.live_trading_lock import LiveLockReport

    r = LiveLockReport(unlocked=True, failed=[], details={}, gates=[])
    assert r.connect_ready is False
    assert r.orders_ready is False
    # bool(blockers) == (not ready) must survive the empty-gates case.
    assert r.connect_blockers(), "empty-gates report must name a blocker"
    assert r.order_blockers(), "empty-gates report must name a blocker"


@pytest.mark.asyncio
async def test_unreadable_toggle_reports_unreadable_not_not_enabled(
    patched_paths, monkeypatch
):
    """P.96 — the PRODUCTION `_live_enabled` callable used to swallow a
    storage error into `return False`, so gate 1's P.95 fail-closed
    branch was DEAD and an unreadable toggle rendered as the MISLEADING
    detail "not enabled" (telling the operator to flip a toggle that may
    already be on). The callable now propagates; the lock catches it into
    `toggle_err` and reports the honest reason. Fail-closed either way.
    """
    import sqlite3
    from types import SimpleNamespace

    from app.lifespan import build_live_lock

    monkeypatch.delenv("LIVE_TRADING_ENABLED", raising=False)

    class _BrokenRepo:
        async def get(self, key):
            raise sqlite3.OperationalError("database is locked")

    app = SimpleNamespace(
        state=SimpleNamespace(
            settings=SimpleNamespace(live_trading_enabled=False),
            alpaca=None,
            trading_venue=None,
        )
    )
    lock = build_live_lock(app, engine_state_repo=_BrokenRepo())
    report = await lock.is_unlocked()

    env = _gate(report, "env")
    assert env.passing is False
    assert "could not be read" in (env.detail or "")
    assert report.details.get("env", "").startswith("unreadable")
    assert report.details.get("env") != "not enabled"
    assert report.unlocked is False
    # The evaluation must never crash — a FULL report came back.
    # (Counted from the registry so a future gate can't silently drop one.)
    from app.modules.executor.live_trading_lock import GATE_LABELS

    assert len(report.gates) == len(GATE_LABELS)
