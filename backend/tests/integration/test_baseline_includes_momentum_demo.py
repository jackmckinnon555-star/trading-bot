"""Baseline runner composition in DEMO mode.

P.41.K originally required MOMENTUM_DEMO IN the baseline runner (so a
keyless DEMO always had at least one trading strategy). **P.61 reversed
that**: MOMENTUM_DEMO became `visual_only=True` — a pure heartbeat that
emits thoughts but places NO order (it was the −$4k random-walk bleeder),
so the lifespan baseline filter (`lifespan.py` ~1856-1859) now EXCLUDES
`visual_only` strategies. The keyless DEMO instead has the 10 real
strategies (MOMENTUM_V2, CALENDAR, EARNINGS, PAIRS, ORB, SMALL_CAP, RSI2,
DONCHIAN, CROSS_ASSET, LOW_VOL), so the "baseline never empty" invariant
still holds without the heartbeat.

P.72 — this test was left asserting the pre-P.61 inclusion (it wasn't in
the ship-gate integration batches after P.61) and had gone stale; it now
pins the CURRENT intended behavior: MOMENTUM_DEMO is excluded, baseline
is still non-empty.
"""
from __future__ import annotations
from pathlib import Path

import pytest
import pytest_asyncio


@pytest_asyncio.fixture
async def demo_boot_app(monkeypatch, tmp_path: Path):
    """Boot lifespan with no Alpaca creds (DEMO) + first-run marker
    cleared so baseline auto-enables. Yields the booted app."""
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
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'app.db'}",
    )

    from app.lifespan import lifespan as lifespan_cm

    async with lifespan_cm(app):
        yield app


@pytest.mark.asyncio
async def test_baseline_excludes_visual_only_and_hello_world(demo_boot_app):
    """P.61 — the baseline runner must EXCLUDE the visual-only
    MOMENTUM_DEMO heartbeat (it places no order — it was the −$4k
    random-walk bleeder) and the HELLO_WORLD smoke no-op, while still
    carrying the real cited strategies so the book is non-empty."""
    app = demo_boot_app
    baseline_runner = getattr(app.state, "baseline_runner", None)
    assert baseline_runner is not None, (
        "baseline_runner not constructed during lifespan boot — "
        "auto-enable path may have failed."
    )

    strat_ids = [s.id for s in baseline_runner.strategies]
    # Visual-only heartbeat + smoke no-op are both excluded (P.61).
    assert "MOMENTUM_DEMO" not in strat_ids, (
        f"MOMENTUM_DEMO is visual_only (P.61) and must NOT trade in the "
        f"baseline book. Got: {strat_ids}"
    )
    assert "HELLO_WORLD" not in strat_ids, (
        f"HELLO_WORLD should not be registered for baseline. Got: {strat_ids}"
    )
    # But the real strategies ARE present — the book is non-empty.
    # (P.84 — MOMENTUM_V2 retired; pin on SMALL_CAP_RUNNER instead.)
    assert "SMALL_CAP_RUNNER" in strat_ids, (
        f"expected the real cited strategies in the baseline book. "
        f"Got: {strat_ids}"
    )


@pytest.mark.asyncio
async def test_baseline_strategies_list_is_non_empty(demo_boot_app):
    """Belt-and-suspenders: regardless of which strategies are
    registered, the baseline runner must never have an empty list in
    DEMO. (The empty case would trip the new
    BASELINE_NO_STRATEGIES_REGISTERED audit row.)"""
    app = demo_boot_app
    baseline_runner = getattr(app.state, "baseline_runner", None)
    assert baseline_runner is not None
    assert len(baseline_runner.strategies) > 0, (
        "Baseline runner has zero strategies — operators would see "
        "no trades. Check the lifespan filter and the primary "
        "orchestrator's strategy registration."
    )
