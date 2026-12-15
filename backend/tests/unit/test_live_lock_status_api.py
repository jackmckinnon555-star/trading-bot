"""P.72 lock-in (re-pinned for P.91) — /api/live-trading lock-status +
clear-kill-flag coverage.

P.91 — the endpoint no longer builds its own lock; it reads the ONE shared
evaluator on `app.state.live_lock` (the same instance the mode switch and
every LIVE submit consult) and returns the typed `gates` list the lock
itself produces (key/label/passing/hint/required_for_connect/detail). The
flag files resolve under `paths.user_data_dir()` (TRA_DATA_DIR-isolated
by conftest), not the process CWD.

Handler-direct harness with a real LiveTradingLock wired to fake
callables (gate 2 / gate 6) so every gate can be toggled.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app import paths
from app.api.live_lock import ClearKillFlagBody, clear_kill_flag, lock_status
from app.modules.executor.live_trading_lock import LiveTradingLock


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch):
    """Both env gates OFF unless a test opts in; flag files under the
    conftest-isolated user data dir (module overrides cleared)."""
    import app.modules.executor.live_trading_lock as ltl

    monkeypatch.setattr(ltl, "KILL_FLAG", None)
    monkeypatch.setattr(ltl, "UNLOCK_FLAG", None)
    monkeypatch.setattr(ltl, "QUIZ_FLAG", None)
    monkeypatch.delenv("LIVE_TRADING_ENABLED", raising=False)
    monkeypatch.delenv("CONFIRM_LIVE", raising=False)


def _gates_by_key(body: dict) -> dict[str, dict]:
    return {g["key"]: g for g in body["gates"]}


class FakeAudit:
    def __init__(self):
        self.rows: list[tuple[str, dict]] = []

    async def record(self, *, action: str, user: str, payload: dict):
        self.rows.append((action, payload))


def _lock(*, key_ok: bool = False, account_ok: bool = False, live_enabled=None):
    return LiveTradingLock(
        live_enabled=live_enabled,
        key_verified=(lambda: {"at": "x", "key_last4": "1234"}) if key_ok else (lambda: None),
        account_check=(lambda: (True, "ACTIVE")) if account_ok else (lambda: (False, "no probe")),
    )


def _request(audit=None, mode: str = "PAPER", lock=None) -> SimpleNamespace:
    state = SimpleNamespace(
        audit_logger=audit,
        settings=SimpleNamespace(mode=mode),
        live_lock=lock if lock is not None else _lock(),
    )
    return SimpleNamespace(app=SimpleNamespace(state=state))


# ───────────────────────── lock-status gates ─────────────────────────


@pytest.mark.asyncio
async def test_default_state_only_kill_gate_passes():
    body = await lock_status(_request())
    assert body["status"] == "ok"
    assert body["unlocked"] is False
    assert body["connect_ready"] is False
    gates = _gates_by_key(body)
    assert list(gates) == [
        "env", "key", "unlock_flag", "quiz", "kill_flag", "engine_kill",
        "account",
    ]
    assert gates["env"]["passing"] is False
    assert gates["key"]["passing"] is False
    assert gates["unlock_flag"]["passing"] is False
    assert gates["quiz"]["passing"] is False
    assert gates["kill_flag"]["passing"] is True
    assert gates["engine_kill"]["passing"] is True
    assert gates["account"]["passing"] is False
    # P.100 P0.5 — gate 7 ("engine_kill") also passes here: these locks
    # are built without the probe, and a gate we cannot evaluate must not
    # fail. Totals counted from the registry so they can't drift again.
    from app.modules.executor.live_trading_lock import GATE_LABELS

    assert body["passing_count"] == 2
    assert body["total_count"] == len(GATE_LABELS)
    assert body["kill_flag"] is None
    # The gate rows carry the connect/order distinction for the UI.
    assert gates["unlock_flag"]["required_for_connect"] is False
    assert all(gates[k]["required_for_connect"] for k in ("env", "key", "quiz", "kill_flag", "account"))
    assert all(g["hint"] for g in body["gates"])


@pytest.mark.asyncio
async def test_env_gate_toggles_with_env_var(monkeypatch):
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "1")
    body = await lock_status(_request())
    assert _gates_by_key(body)["env"]["passing"] is True
    assert "live_trading_not_enabled" not in body["failed"]


@pytest.mark.asyncio
async def test_env_gate_toggles_with_persisted_toggle():
    async def _on():
        return True

    body = await lock_status(_request(lock=_lock(live_enabled=_on)))
    assert _gates_by_key(body)["env"]["passing"] is True


@pytest.mark.asyncio
async def test_key_gate_and_account_gate_follow_the_lock_callables():
    body = await lock_status(_request(lock=_lock(key_ok=True, account_ok=True)))
    gates = _gates_by_key(body)
    assert gates["key"]["passing"] is True
    assert gates["account"]["passing"] is True
    assert gates["account"]["detail"] == "ACTIVE"


@pytest.mark.asyncio
async def test_unlock_flag_today_passes_stale_fails():
    LiveTradingLock.write_unlock_flag()  # writes today's date
    body = await lock_status(_request())
    assert _gates_by_key(body)["unlock_flag"]["passing"] is True

    paths.unlock_flag_path().write_text("2020-01-01")
    body = await lock_status(_request())
    assert _gates_by_key(body)["unlock_flag"]["passing"] is False
    assert any(f.startswith("unlock_flag_stale_date") for f in body["failed"])


@pytest.mark.asyncio
async def test_quiz_fresh_passes_expired_fails():
    LiveTradingLock.write_quiz_completed()
    body = await lock_status(_request())
    assert _gates_by_key(body)["quiz"]["passing"] is True

    stale = (datetime.now(UTC) - timedelta(days=31)).isoformat()
    paths.quiz_completed_path().write_text(stale)
    body = await lock_status(_request())
    assert _gates_by_key(body)["quiz"]["passing"] is False
    assert any(f.startswith("quiz_expired") for f in body["failed"])


@pytest.mark.asyncio
async def test_active_kill_flag_fails_gate_and_shapes_rich_block():
    until = datetime.now(UTC) + timedelta(days=3)
    LiveTradingLock.write_kill_flag(
        until=until, tier="KILL_7D", reason="DAILY_LOSS_10PCT_7D", loss_pct=-0.103
    )
    body = await lock_status(_request())
    assert _gates_by_key(body)["kill_flag"]["passing"] is False
    assert any(f.startswith("kill_flag_active_until") for f in body["failed"])
    kf = body["kill_flag"]
    assert kf["until"] == until.isoformat()
    assert kf["expired"] is False
    assert kf["tier"] == "KILL_7D"
    assert kf["reason"] == "DAILY_LOSS_10PCT_7D"
    assert kf["loss_pct"] == pytest.approx(-0.103)
    assert kf["written_at"]  # explicit written_at= line, not mtime
    # The raw file text must NOT leak into the UI block.
    assert "raw" not in kf


@pytest.mark.asyncio
async def test_legacy_single_line_kill_flag_still_parses():
    until = datetime.now(UTC) + timedelta(hours=6)
    kf_path = paths.kill_flag_path()
    kf_path.parent.mkdir(parents=True, exist_ok=True)
    kf_path.write_text(f"until={until.isoformat()}")
    body = await lock_status(_request())
    kf = body["kill_flag"]
    assert kf["until"] == until.isoformat()
    assert kf["expired"] is False
    assert "tier" not in kf
    # Falls back to file mtime for written_at.
    assert kf.get("written_at")


@pytest.mark.asyncio
async def test_expired_kill_flag_passes_gate_and_reports_expired():
    until = datetime.now(UTC) - timedelta(days=1)
    LiveTradingLock.write_kill_flag(until=until, tier="KILL_24H")
    body = await lock_status(_request())
    assert _gates_by_key(body)["kill_flag"]["passing"] is True
    assert body["details"].get("kill_flag") == "expired_ok_to_clear"
    assert body["kill_flag"]["expired"] is True


@pytest.mark.asyncio
async def test_all_six_gates_green_unlocks(monkeypatch):
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "1")
    LiveTradingLock.write_unlock_flag()
    LiveTradingLock.write_quiz_completed()
    body = await lock_status(_request(lock=_lock(key_ok=True, account_ok=True)))
    assert body["unlocked"] is True
    assert body["connect_ready"] is True
    assert body["failed"] == []
    assert body["passing_count"] == 7  # P.100 P0.5 — incl. gate 7


@pytest.mark.asyncio
async def test_connect_ready_without_arm_today(monkeypatch):
    """Five gates green + not armed → may CONNECT, may not ORDER."""
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "1")
    LiveTradingLock.write_quiz_completed()
    body = await lock_status(_request(lock=_lock(key_ok=True, account_ok=True)))
    assert body["connect_ready"] is True
    assert body["unlocked"] is False
    assert body["passing_count"] == 6  # P.100 P0.5 — incl. gate 7


@pytest.mark.asyncio
async def test_status_reads_the_shared_state_lock_and_invalidates_its_cache():
    lock = _lock(key_ok=True, account_ok=True)
    # Prime the executor-side cache with a stale report, then hit the API.
    stale = await lock.report_cached()
    assert stale.unlocked is False
    await lock_status(_request(lock=lock))
    # After the API call the cache is dropped, so the next cached read is fresh.
    assert lock._cached is None


# ───────────────────────── clear-kill-flag ─────────────────────────


@pytest.mark.asyncio
async def test_clear_requires_confirm_true():
    with pytest.raises(HTTPException) as exc:
        await clear_kill_flag(ClearKillFlagBody(confirm=False), _request())
    assert exc.value.status_code == 400
    # Body default is confirm=False too.
    with pytest.raises(HTTPException):
        await clear_kill_flag(ClearKillFlagBody(), _request())


@pytest.mark.asyncio
async def test_clear_removes_flag_audits_and_returns_refreshed_status():
    until = datetime.now(UTC) + timedelta(days=7)
    LiveTradingLock.write_kill_flag(until=until, tier="KILL_7D", loss_pct=-0.11)
    audit = FakeAudit()
    body = await clear_kill_flag(
        ClearKillFlagBody(confirm=True), _request(audit=audit, mode="demo")
    )
    assert not paths.kill_flag_path().exists()
    assert body["kill_flag"] is None
    assert not any(f.startswith("kill_flag") for f in body["failed"])
    assert len(audit.rows) == 1
    action, payload = audit.rows[0]
    assert action == "LIVE_TRADING_KILL_FLAG_CLEARED"
    assert payload["had_flag"] is True
    assert payload["tier"] == "KILL_7D"
    assert payload["mode"] == "DEMO"  # normalized upper


@pytest.mark.asyncio
async def test_clear_is_idempotent_when_no_flag_exists():
    audit = FakeAudit()
    body = await clear_kill_flag(
        ClearKillFlagBody(confirm=True), _request(audit=audit)
    )
    assert body["status"] == "ok"
    action, payload = audit.rows[0]
    assert payload["had_flag"] is False


def test_flag_files_never_resolve_to_process_cwd(tmp_path, monkeypatch):
    """P.91 regression pin — the lock's files live under user_data_dir(),
    so a packaged app and the API can never disagree on the path."""
    monkeypatch.chdir(tmp_path)
    assert not str(paths.kill_flag_path()).startswith(str(tmp_path / "data"))
    assert Path(paths.kill_flag_path()).parent == paths.user_data_dir()
