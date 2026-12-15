"""P.41.I — first-run auto-enable for baseline subsystem.

Verifies the lifespan boot logic at app/lifespan.py:

  1. When `paths.is_first_run()` is True AND no engine_state.baseline_config
     exists, the lifespan writes `{"enabled": True}` to engine_state +
     calls `paths.mark_onboarded()` at the end.

  2. When `is_first_run()` is False (subsequent boot) AND
     `baseline_config={"enabled": False}` exists (operator explicitly
     disabled it earlier), the lifespan respects the False and does NOT
     auto-enable.
"""
from __future__ import annotations
from pathlib import Path

import pytest
import pytest_asyncio


@pytest_asyncio.fixture
async def fresh_first_run_app(monkeypatch, tmp_path: Path):
    """Boot lifespan with paths.is_first_run() forced to True.

    Same as the canonical `app` fixture but adds:
      - chdir tmp_path (already in canonical)
      - monkeypatch `app.paths.first_run_marker_path` to point under tmp_path
        so `is_first_run()` returns True (no marker file exists yet)
      - monkeypatch `app.paths.user_data_dir` to tmp_path (artifact roots)
    """
    monkeypatch.setenv("ALPACA_KEY", "")
    monkeypatch.setenv("ALPACA_SECRET", "")
    monkeypatch.setenv(
        "DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    )
    monkeypatch.chdir(tmp_path)

    from app import paths as _paths

    user_dir = tmp_path / "_userdata"
    user_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(_paths, "user_data_dir", lambda: user_dir)
    monkeypatch.setattr(
        _paths, "first_run_marker_path", lambda: user_dir / ".onboarded"
    )

    from app.config import Settings
    from app.db.models import Base
    from app.db.session import Database
    from app.main import create_app

    pre_db = await Database.connect(f"sqlite+aiosqlite:///{tmp_path / 'app.db'}")
    await pre_db.run_pragmas()
    async with pre_db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await pre_db.close()

    app = create_app()
    app.state.settings = Settings(
        alpaca_key="",
        alpaca_secret="",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'app.db'}",
    )

    from app.lifespan import lifespan as lifespan_cm

    async with lifespan_cm(app):
        yield app, user_dir


@pytest.mark.asyncio
async def test_first_run_auto_enables_baseline(fresh_first_run_app):
    """On first boot, engine_state.baseline_config gets enabled=True
    AND .onboarded marker is written."""
    app, user_dir = fresh_first_run_app

    state_repo = app.state.engine_state_repo
    cfg = await state_repo.get("baseline_config")
    assert cfg is not None
    assert cfg.get("enabled") is True
    assert cfg.get("auto_enabled_on_first_run") is True

    # Mark file written by mark_onboarded() before yield
    marker = user_dir / ".onboarded"
    assert marker.exists()


@pytest_asyncio.fixture
async def subsequent_boot_with_operator_disabled(monkeypatch, tmp_path: Path):
    """Boot lifespan with `is_first_run() == False` AND
    `baseline_config={"enabled": False}` already in engine_state.

    Simulates an operator who explicitly turned baseline OFF on a prior
    boot — we want to make sure the auto-enable logic respects that.
    """
    monkeypatch.setenv("ALPACA_KEY", "")
    monkeypatch.setenv("ALPACA_SECRET", "")
    monkeypatch.setenv(
        "DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    )
    monkeypatch.chdir(tmp_path)

    from app import paths as _paths

    user_dir = tmp_path / "_userdata"
    user_dir.mkdir(parents=True, exist_ok=True)
    # Pre-mark onboarded so is_first_run() returns False.
    marker = user_dir / ".onboarded"
    marker.write_text("2026-05-01T00:00:00")
    monkeypatch.setattr(_paths, "user_data_dir", lambda: user_dir)
    monkeypatch.setattr(
        _paths, "first_run_marker_path", lambda: marker
    )

    from app.config import Settings
    from app.db.models import Base
    from app.db.session import Database
    from app.db.repos.engine_state_repo import EngineStateRepo
    from app.main import create_app

    db_url = f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    pre_db = await Database.connect(db_url)
    await pre_db.run_pragmas()
    async with pre_db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    # Seed the operator-disabled baseline preference BEFORE lifespan boots.
    pre_state = EngineStateRepo(pre_db)
    await pre_state.set("baseline_config", {"enabled": False})
    await pre_db.close()

    app = create_app()
    app.state.settings = Settings(
        alpaca_key="",
        alpaca_secret="",
        database_url=db_url,
    )

    from app.lifespan import lifespan as lifespan_cm

    async with lifespan_cm(app):
        yield app


@pytest.mark.asyncio
async def test_subsequent_boot_respects_operator_disable(
    subsequent_boot_with_operator_disabled,
):
    """Operator explicit `enabled=False` survives boot — does NOT get
    overwritten to True by the first-run auto-enable path."""
    app = subsequent_boot_with_operator_disabled

    cfg = await app.state.engine_state_repo.get("baseline_config")
    assert cfg is not None
    assert cfg.get("enabled") is False
    # Should NOT have the auto_enabled_on_first_run flag — that's only
    # set when the auto-enable path runs.
    assert "auto_enabled_on_first_run" not in cfg
