"""P.72 audit — GET /api/live-trading/lock-status gate mapping + kill_flag shaping.

The dashboard's live-lock widget renders whatever this endpoint returns:
six gate rows (``gates[].passing`` via ``_gate_passing``), the
``passing_count``/``total_count`` header math, and the parsed
``kill_flag`` block (``_kill_flag_block`` strips ``raw`` and the mtime
fallback key from ``read_kill_flag_meta``'s dict). None of that mapping
layer was covered — the unit tests pin ``LiveTradingLock`` itself and
``test_api_clear_kill_flag.py`` pins the POST clear endpoint, but nothing
proved that toggling each on-disk/env input flips the right gate row, or
that the RICH multi-line kill flag vs the LEGACY single-line flag produce
the documented block shapes (explicit ``written_at`` line vs mtime
fallback). This file covers exactly that read-side contract. It does NOT
re-test the clear-kill-flag endpoint.
"""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest


@pytest.fixture
def lock_paths(monkeypatch, tmp_path):
    """Repoint the lock's flag files at tmp_path and clear the two env
    gates so every test starts from a deterministic all-locked state."""
    import app.modules.executor.live_trading_lock as ltl

    flag_dir = tmp_path / "lock_flags"
    flag_dir.mkdir()
    monkeypatch.setattr(ltl, "DATA_DIR", flag_dir)
    monkeypatch.setattr(ltl, "UNLOCK_FLAG", flag_dir / "live_trading_unlocked.flag")
    monkeypatch.setattr(ltl, "KILL_FLAG", flag_dir / "live_trading_kill.flag")
    monkeypatch.setattr(ltl, "QUIZ_FLAG", flag_dir / "live_trading_quiz_completed.txt")
    monkeypatch.delenv("LIVE_TRADING_ENABLED", raising=False)
    monkeypatch.delenv("CONFIRM_LIVE", raising=False)
    return flag_dir


def _gate(body: dict, key: str) -> dict:
    return next(g for g in body["gates"] if g["key"] == key)


async def _status(client) -> dict:
    r = await client.get("/api/live-trading/lock-status")
    assert r.status_code == 200, r.text
    return r.json()


# ─────────────────────────── baseline + per-gate toggles ───────────────────────────


@pytest.mark.asyncio
async def test_base_state_only_kill_gate_passes_and_no_kill_block(client, lock_paths):
    """Fresh state: no env vars, no flag files → only the kill_flag gate
    passes (absence IS the pass condition) and the kill_flag block is None."""
    body = await _status(client)
    assert body["status"] == "ok"
    # P.91 — gate 2 is "live key saved + verified" (the CLI flag is gone),
    # gate 6 is "live account usable" (was the never-wired equity hook).
    # P.100 P0.5 — "engine_kill" is gate 7 (order-time only).
    assert [g["key"] for g in body["gates"]] == [
        "env", "key", "unlock_flag", "quiz", "kill_flag", "engine_kill",
        "account",
    ]
    for g in body["gates"]:
        assert g["label"] and g["hint"]  # UI renders both verbatim
        assert "required_for_connect" in g
    for key in ("env", "key", "unlock_flag", "quiz", "account"):
        assert _gate(body, key)["passing"] is False, key
    assert _gate(body, "kill_flag")["passing"] is True
    assert _gate(body, "engine_kill")["passing"] is True
    # P.100 P0.5 — gate 7 ("engine_kill") also passes here: these locks
    # are built without the probe, and a gate we cannot evaluate must not
    # fail. Totals counted from the registry so they can't drift again.
    from app.modules.executor.live_trading_lock import GATE_LABELS

    assert body["passing_count"] == 2
    assert body["total_count"] == len(GATE_LABELS)
    assert body["unlocked"] is False
    # No flag on disk → block absent entirely (widget hides the panel).
    assert body["kill_flag"] is None


@pytest.mark.asyncio
async def test_env_gate_requires_exactly_1(client, lock_paths, monkeypatch):
    # The lock demands the literal "1" — "true" must NOT pass.
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "true")
    body = await _status(client)
    assert _gate(body, "env")["passing"] is False
    assert "live_trading_not_enabled" in body["failed"]

    monkeypatch.setenv("LIVE_TRADING_ENABLED", "1")
    body = await _status(client)
    assert _gate(body, "env")["passing"] is True
    assert body["details"]["env"] == "ok"
    assert "live_trading_not_enabled" not in body["failed"]


@pytest.mark.asyncio
async def test_key_gate_follows_the_verified_live_key(app, client, lock_paths, monkeypatch):
    """P.91 — gate 2 passes only when a LIVE-slot key is saved AND
    `engine_state.live_key_verified` matches its last-4 (stamped by the
    credential test against the real-money host). CONFIRM_LIVE is dead."""
    from app.modules import secrets as _secrets

    monkeypatch.setenv("CONFIRM_LIVE", "TRUE")  # must be ignored now
    body = await _status(client)
    assert _gate(body, "key")["passing"] is False
    assert "live_key_not_verified" in body["failed"]
    assert "cli" not in body["details"]

    # A saved live key with a MATCHING verification stamp → gate 2 passes.
    monkeypatch.setattr(
        _secrets, "get",
        lambda tenant, name: {"alpaca_live_key": "AKLIVEFAKEFAKE9999",
                              "alpaca_live_secret": "s" * 30}.get(name, ""),
    )
    await app.state.engine_state_repo.set(
        "live_key_verified",
        {"at": datetime.now(UTC).isoformat(), "key_last4": "9999",
         "profile": {"status": "ACTIVE", "equity": 21000.0,
                     "trading_blocked": False, "account_blocked": False}},
    )
    body = await _status(client)
    assert _gate(body, "key")["passing"] is True
    assert body["details"]["key"] == "ok"
    # ...and gate 6 uses that fresh verified profile while no live client
    # is connected (PAPER/DEMO): ACTIVE + equity > 0 → passing.
    assert _gate(body, "account")["passing"] is True

    # A stamp for a DIFFERENT key (last-4 mismatch) does not count.
    await app.state.engine_state_repo.set(
        "live_key_verified", {"at": datetime.now(UTC).isoformat(), "key_last4": "0000"},
    )
    body = await _status(client)
    assert _gate(body, "key")["passing"] is False


@pytest.mark.asyncio
async def test_unlock_flag_gate_today_passes_stale_fails(client, lock_paths):
    from app.modules.executor.live_trading_lock import LiveTradingLock

    LiveTradingLock.write_unlock_flag()  # writes today's date
    body = await _status(client)
    assert _gate(body, "unlock_flag")["passing"] is True
    assert body["details"]["unlock_flag"] == "ok"

    # Yesterday's flag is stale — the daily re-arm ritual is the point.
    stale = (date.today() - timedelta(days=1)).isoformat()
    (lock_paths / "live_trading_unlocked.flag").write_text(stale)
    body = await _status(client)
    assert _gate(body, "unlock_flag")["passing"] is False
    assert any(f.startswith("unlock_flag_stale_date(") for f in body["failed"])


@pytest.mark.asyncio
async def test_quiz_gate_fresh_passes_expired_fails(client, lock_paths):
    quiz = lock_paths / "live_trading_quiz_completed.txt"

    quiz.write_text(datetime.now(UTC).isoformat())
    body = await _status(client)
    assert _gate(body, "quiz")["passing"] is True
    assert float(body["details"]["quiz_age_days"]) < 1.0

    quiz.write_text((datetime.now(UTC) - timedelta(days=40)).isoformat())
    body = await _status(client)
    assert _gate(body, "quiz")["passing"] is False
    assert any(f.startswith("quiz_expired(") for f in body["failed"])


@pytest.mark.asyncio
async def test_kill_flag_gate_active_blocks_expired_passes(client, lock_paths):
    from app.modules.executor.live_trading_lock import LiveTradingLock

    # Active (until in the future) → gate fails, block says not expired.
    LiveTradingLock.write_kill_flag(until=datetime.now(UTC) + timedelta(hours=6))
    body = await _status(client)
    assert _gate(body, "kill_flag")["passing"] is False
    assert any(f.startswith("kill_flag_active_until(") for f in body["failed"])
    assert body["kill_flag"]["expired"] is False
    assert body["unlocked"] is False

    # Expired (until in the past) → gate passes again, but the block is
    # still returned (expired=true) so the operator sees there's a stale
    # flag to clear.
    # P.100 review C03 (deliberate update) — a write can no longer SHORTEN
    # an active lockout, so the active flag is cleared first to stage the
    # expired one.
    LiveTradingLock.clear_kill_flag()
    LiveTradingLock.write_kill_flag(until=datetime.now(UTC) - timedelta(hours=6))
    body = await _status(client)
    assert _gate(body, "kill_flag")["passing"] is True
    assert body["details"]["kill_flag"] == "expired_ok_to_clear"
    assert body["kill_flag"]["expired"] is True


@pytest.mark.asyncio
async def test_all_six_gates_green_via_the_shared_state_lock(
    app, client, lock_paths, monkeypatch
):
    """P.91 — the endpoint reads `app.state.live_lock` (the ONE evaluator
    the mode switch + every LIVE submit use). With every real input green
    the report is 6/6, `unlocked` and `connect_ready`."""
    from app.modules import secrets as _secrets
    from app.modules.executor.live_trading_lock import LiveTradingLock

    monkeypatch.setenv("LIVE_TRADING_ENABLED", "1")
    monkeypatch.setattr(
        _secrets, "get",
        lambda tenant, name: {"alpaca_live_key": "AKLIVEFAKEFAKE9999",
                              "alpaca_live_secret": "s" * 30}.get(name, ""),
    )
    await app.state.engine_state_repo.set(
        "live_key_verified",
        {"at": datetime.now(UTC).isoformat(), "key_last4": "9999",
         "profile": {"status": "ACTIVE", "equity": 21000.0,
                     "trading_blocked": False, "account_blocked": False}},
    )
    LiveTradingLock.write_unlock_flag()
    LiveTradingLock.write_quiz_completed()

    body = await _status(client)
    assert body["failed"] == []
    assert body["passing_count"] == 7  # P.100 P0.5 — incl. gate 7
    assert body["unlocked"] is True
    assert body["connect_ready"] is True
    assert _gate(body, "account")["passing"] is True


@pytest.mark.asyncio
async def test_five_green_without_arm_today_is_connect_ready_not_orders_ready(
    app, client, lock_paths, monkeypatch
):
    """Gate 3 (armed today) is an ORDER-time gate: without it the operator
    may CONNECT (5/6, connect_ready) but `unlocked` stays False."""
    from app.modules import secrets as _secrets
    from app.modules.executor.live_trading_lock import LiveTradingLock

    monkeypatch.setenv("LIVE_TRADING_ENABLED", "1")
    monkeypatch.setattr(
        _secrets, "get",
        lambda tenant, name: {"alpaca_live_key": "AKLIVEFAKEFAKE9999",
                              "alpaca_live_secret": "s" * 30}.get(name, ""),
    )
    await app.state.engine_state_repo.set(
        "live_key_verified",
        {"at": datetime.now(UTC).isoformat(), "key_last4": "9999",
         "profile": {"status": "ACTIVE", "equity": 21000.0,
                     "trading_blocked": False, "account_blocked": False}},
    )
    LiveTradingLock.write_quiz_completed()

    body = await _status(client)
    assert body["passing_count"] == 6  # P.100 P0.5 — incl. gate 7
    assert body["unlocked"] is False
    assert body["connect_ready"] is True
    assert _gate(body, "unlock_flag")["passing"] is False
    assert _gate(body, "unlock_flag")["required_for_connect"] is False
    assert body["passing_count"] == sum(1 for g in body["gates"] if g["passing"])


@pytest.mark.asyncio
async def test_blocked_verified_profile_fails_account_gate(app, client, lock_paths, monkeypatch):
    from app.modules import secrets as _secrets

    monkeypatch.setattr(
        _secrets, "get",
        lambda tenant, name: {"alpaca_live_key": "AKLIVEFAKEFAKE9999",
                              "alpaca_live_secret": "s" * 30}.get(name, ""),
    )
    await app.state.engine_state_repo.set(
        "live_key_verified",
        {"at": datetime.now(UTC).isoformat(), "key_last4": "9999",
         "profile": {"status": "ACTIVE", "equity": 21000.0,
                     "trading_blocked": True, "account_blocked": False}},
    )
    body = await _status(client)
    assert _gate(body, "key")["passing"] is True
    assert _gate(body, "account")["passing"] is False
    assert "BLOCKED" in (_gate(body, "account")["detail"] or "")


# ─────────────────────────── kill_flag block shaping ───────────────────────────


@pytest.mark.asyncio
async def test_kill_flag_block_rich_multiline_shape(client, lock_paths):
    """RICH flag (P.45.AA writer): the block must carry exactly
    until/expired/tier/reason/loss_pct/written_at — with `raw` and the
    `written_at_mtime` fallback stripped, and `written_at` sourced from
    the file's explicit line (not the mtime)."""
    from app.modules.executor.live_trading_lock import LiveTradingLock

    until = datetime.now(UTC) + timedelta(days=7)
    LiveTradingLock.write_kill_flag(
        until=until,
        tier="KILL_7D",
        reason="DAILY_LOSS_10PCT_7D",
        loss_pct=-0.1234,
    )

    body = await _status(client)
    kf = body["kill_flag"]
    assert kf is not None
    assert set(kf) == {"until", "expired", "tier", "reason", "loss_pct", "written_at"}
    assert kf["until"] == until.isoformat()
    assert kf["expired"] is False
    assert kf["tier"] == "KILL_7D"
    assert kf["reason"] == "DAILY_LOSS_10PCT_7D"
    assert abs(kf["loss_pct"] - (-0.1234)) < 1e-9  # parsed back to float

    # written_at == the file's explicit `written_at=` line, verbatim.
    flag_text = (lock_paths / "live_trading_kill.flag").read_text()
    file_written_at = next(
        line.partition("=")[2]
        for line in flag_text.splitlines()
        if line.startswith("written_at=")
    )
    assert kf["written_at"] == file_written_at


@pytest.mark.asyncio
async def test_kill_flag_block_legacy_single_line_mtime_fallback(client, lock_paths):
    """LEGACY flag (pre-P.45.AA single `until=ISO` line): no tier/reason/
    loss_pct keys, and `written_at` falls back to the file mtime."""
    iso = (datetime.now(UTC) + timedelta(days=2)).isoformat()
    flag = lock_paths / "live_trading_kill.flag"
    flag.write_text(f"until={iso}")

    body = await _status(client)
    kf = body["kill_flag"]
    assert kf is not None
    assert set(kf) == {"until", "expired", "written_at"}
    assert kf["until"] == iso
    assert kf["expired"] is False
    mtime_iso = datetime.fromtimestamp(flag.stat().st_mtime, tz=UTC).isoformat()
    assert kf["written_at"] == mtime_iso
    # And the gate itself fails — legacy flags still block live trading.
    assert _gate(body, "kill_flag")["passing"] is False
