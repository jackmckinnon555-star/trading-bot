"""P.45.AA — DEMO lifespan boot clears a stale kill flag.

The 7-day live-trading kill flag is a real-money safety device. Once
written (by a -7%/-10% breaker tier) it persists across reboots until
its `until=` expires. In DEMO that semantics is wrong — virtual money,
no real risk — and operators ended up staring at a 7-day lockdown
left over from the pre-p41.5.7 100x-over-leverage baseline bug with
no in-app way to clear it.

This test boots the real lifespan with a pre-written flag in tmp_path
and asserts the DEMO branch clears it + emits a
DEMO_KILL_FLAG_CLEARED_ON_BOOT audit row.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest


@pytest.mark.asyncio
async def test_demo_boot_clears_stale_kill_flag(monkeypatch, tmp_path):
    """Stale kill flag + DEMO mode boot → flag removed + audit row."""
    monkeypatch.setenv("ALPACA_KEY", "")
    monkeypatch.setenv("ALPACA_SECRET", "")
    monkeypatch.setenv("MODE", "")
    monkeypatch.setenv("DEMO_REPLAY_LOOP", "0")
    monkeypatch.setenv(
        "DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    )
    monkeypatch.chdir(tmp_path)

    # Repoint the kill flag at tmp_path BEFORE writing it.
    import app.modules.executor.live_trading_lock as ltl
    flag_path = tmp_path / "live_trading_kill.flag"
    monkeypatch.setattr(ltl, "DATA_DIR", tmp_path)
    monkeypatch.setattr(ltl, "KILL_FLAG", flag_path)

    # Pre-write a kill flag that would otherwise block the operator
    # for 5 days. Use the new extended format so the audit row carries
    # tier + reason.
    ltl.LiveTradingLock.write_kill_flag(
        until=datetime.now(UTC) + timedelta(days=5),
        tier="KILL_7D",
        reason="DAILY_LOSS_10PCT_7D",
        loss_pct=-0.103,
    )
    assert flag_path.exists()

    from app.config import Settings
    from app.db.models import Base
    from app.db.session import Database
    from app.lifespan import lifespan as lifespan_cm
    from app.main import create_app

    pre_db = await Database.connect(
        f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    )
    await pre_db.run_pragmas()
    async with pre_db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await pre_db.close()

    app = create_app()
    app.state.settings = Settings(
        alpaca_key="",
        alpaca_secret="",
        mode="",  # auto-DEMO
        demo_replay_loop=False,
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'app.db'}",
    )

    async with lifespan_cm(app):
        # Boot completed.
        # 1. Flag is GONE.
        assert not flag_path.exists(), (
            "DEMO boot did not clear stale kill flag"
        )
        # 2. Audit row emitted.
        audit_repo = app.state.audit_repo
        rows = await audit_repo.recent(limit=50)
        actions = [r.action for r in rows]
        assert "DEMO_KILL_FLAG_CLEARED_ON_BOOT" in actions, (
            f"DEMO_KILL_FLAG_CLEARED_ON_BOOT missing from {actions}"
        )


@pytest.mark.asyncio
async def test_paper_boot_does_not_clear_kill_flag(monkeypatch, tmp_path):
    """Regression guard: PAPER mode must NEVER auto-clear the kill
    flag — the whole point of the flag is to survive reboots."""
    monkeypatch.setenv("ALPACA_KEY", "FAKE")
    monkeypatch.setenv("ALPACA_SECRET", "FAKE")
    monkeypatch.setenv("MODE", "PAPER")
    monkeypatch.setenv("DEMO_REPLAY_LOOP", "0")
    monkeypatch.setenv(
        "DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    )
    monkeypatch.chdir(tmp_path)

    import app.modules.executor.live_trading_lock as ltl
    flag_path = tmp_path / "live_trading_kill.flag"
    monkeypatch.setattr(ltl, "DATA_DIR", tmp_path)
    monkeypatch.setattr(ltl, "KILL_FLAG", flag_path)

    ltl.LiveTradingLock.write_kill_flag(
        until=datetime.now(UTC) + timedelta(days=5),
        tier="KILL_7D",
        reason="DAILY_LOSS_10PCT_7D",
        loss_pct=-0.103,
    )
    assert flag_path.exists()

    from app.config import Settings
    from app.db.models import Base
    from app.db.session import Database
    from app.lifespan import lifespan as lifespan_cm
    from app.main import create_app

    pre_db = await Database.connect(
        f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    )
    await pre_db.run_pragmas()
    async with pre_db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await pre_db.close()

    app = create_app()
    app.state.settings = Settings(
        alpaca_key="FAKE",
        alpaca_secret="FAKE",
        mode="PAPER",
        demo_replay_loop=False,
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'app.db'}",
    )

    async with lifespan_cm(app):
        # Flag must STILL be present.
        assert flag_path.exists(), (
            "PAPER boot incorrectly cleared the kill flag"
        )


@pytest.mark.asyncio
async def test_demo_boot_preserves_a_live_written_kill_flag(monkeypatch, tmp_path):
    """P.91 review B2-23 — a flag the LIVE breaker wrote (mode=LIVE) is a
    real-money 24h/7d lockout. A DEMO relaunch must NOT erase it (an
    operator could otherwise clear a LIVE lockout by bouncing through
    DEMO); it stays on disk and binds again the moment they return to
    LIVE. The sweep audits DEMO_KILL_FLAG_PRESERVED_LIVE instead."""
    monkeypatch.setenv("ALPACA_KEY", "")
    monkeypatch.setenv("ALPACA_SECRET", "")
    monkeypatch.setenv("MODE", "")
    monkeypatch.setenv("DEMO_REPLAY_LOOP", "0")
    monkeypatch.setenv(
        "DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    )
    monkeypatch.chdir(tmp_path)

    import app.modules.executor.live_trading_lock as ltl
    flag_path = tmp_path / "live_trading_kill.flag"
    monkeypatch.setattr(ltl, "DATA_DIR", tmp_path)
    monkeypatch.setattr(ltl, "KILL_FLAG", flag_path)

    ltl.LiveTradingLock.write_kill_flag(
        until=datetime.now(UTC) + timedelta(days=5),
        tier="KILL_7D",
        reason="DAILY_LOSS_10PCT_7D",
        loss_pct=-0.103,
        mode="LIVE",
    )
    assert flag_path.exists()

    from app.config import Settings
    from app.db.models import Base
    from app.db.session import Database
    from app.lifespan import lifespan as lifespan_cm
    from app.main import create_app

    pre_db = await Database.connect(
        f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    )
    await pre_db.run_pragmas()
    async with pre_db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await pre_db.close()

    app = create_app()
    app.state.settings = Settings(
        alpaca_key="",
        alpaca_secret="",
        mode="",  # auto-DEMO
        demo_replay_loop=False,
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'app.db'}",
    )

    async with lifespan_cm(app):
        assert flag_path.exists(), "DEMO boot erased a LIVE-written kill flag"
        rows = await app.state.audit_repo.recent(limit=50)
        actions = [r.action for r in rows]
        assert "DEMO_KILL_FLAG_PRESERVED_LIVE" in actions, actions
        assert "DEMO_KILL_FLAG_CLEARED_ON_BOOT" not in actions
