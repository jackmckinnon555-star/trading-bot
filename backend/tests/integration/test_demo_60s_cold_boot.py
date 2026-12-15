"""DEMO 60s cold-boot acceptance gate (P.41.F F5).

The "60-second friend-shareable trial" is the platform's headline UX
promise: a fresh user runs `dist/TraTrading-Setup.exe` on a clean PC
with no env vars, no Alpaca keys, no parquet cache, and within ~60s
sees a real virtual trade in the dashboard. Today the trace shows
this works (lifespan auto-DEMO + DemoBroker synthetic-walk fallback +
MomentumDemoStrategy hardcoded 18-symbol universe + bypass-
PromotionGate-in-DEMO). This test guards against future regressions
by verifying — at fast wall-clock — that a virtual trade actually
lands in the trades repo.

Cadence override env vars (test-only):
  TRA_DEMO_MIN_INTERVAL_S = 0   — strategy throttles per-tick instead
                                  of every 8s
  settings.tick_period_seconds = 0.05  — orchestrator ticks at 50ms
                                         instead of 5s

With these overrides, ~20 ticks ≈ 1 second of wall-clock — fast
enough for CI without polluting production behavior.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
import pytest_asyncio


@pytest_asyncio.fixture
async def demo_app_fast(monkeypatch, tmp_path: Path):
    """App fixture booted with MODE=DEMO + fast tick + no min-interval
    throttle. Mirrors the trial-boot scenario but on a fast wall-clock."""
    monkeypatch.setenv("ALPACA_KEY", "")
    monkeypatch.setenv("ALPACA_SECRET", "")
    monkeypatch.setenv("MODE", "DEMO")
    monkeypatch.setenv("DEMO_REPLAY_LOOP", "0")
    # P.41.F F5 — let MomentumDemoStrategy emit on every tick.
    monkeypatch.setenv("TRA_DEMO_MIN_INTERVAL_S", "0")
    monkeypatch.setenv(
        "DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    )
    monkeypatch.chdir(tmp_path)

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
        mode="DEMO",
        demo_replay_loop=False,
        tick_period_seconds=0.05,  # 50ms tick — 20× per second
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'app.db'}",
    )

    from app.lifespan import lifespan as lifespan_cm

    async with lifespan_cm(app):
        yield app


@pytest.mark.asyncio
async def test_demo_cold_boot_heartbeat_is_alive_but_places_no_trade(demo_app_fast):
    """Trial promise (post-P.61): within seconds of a fresh DEMO launch the
    operator sees the bot is ALIVE.

    P.61 made MOMENTUM_DEMO `visual_only` — the random-walk heartbeat was the
    single biggest bleeder (−$4k of synthetic loss), so the orchestrator now
    skips its submit and the baseline runner excludes it. It still EMITS a
    thought each tick (the visual-liveness signal in the BOT THINKING strip),
    but it must place NO real or virtual trade. This test pins both halves:
    the heartbeat thinks, and it never trades.
    """
    from app.modules.strategies.momentum_demo import (
        MomentumDemoStrategy,
        _DEMO_UNIVERSE,
    )

    # MOMENTUM_DEMO must actually be registered + enabled in DEMO mode.
    orch = demo_app_fast.state.orchestrator
    assert orch is not None
    slot = next(
        (s for s in orch.slots.values() if isinstance(s.strategy, MomentumDemoStrategy)),
        None,
    )
    assert slot is not None, (
        "MomentumDemoStrategy not registered in DEMO mode — friend-"
        "shareable trial broken"
    )
    assert slot.enabled, (
        "MomentumDemoStrategy registered but disabled — heartbeat "
        "won't fire on fresh trial boot"
    )
    assert slot.strategy.min_interval_s == 0, (
        "TRA_DEMO_MIN_INTERVAL_S env override not honored"
    )
    assert len(_DEMO_UNIVERSE) >= 5

    trace = demo_app_fast.state.thought_trace
    trades_repo = demo_app_fast.state.trades_repo

    # Wait up to 8s for the heartbeat to record at least one thought (proof of
    # liveness on the synthetic-walk fallback — no parquet cache, no keys).
    deadline = asyncio.get_event_loop().time() + 8.0
    heartbeat_thoughts = 0
    while asyncio.get_event_loop().time() < deadline:
        await asyncio.sleep(0.25)
        heartbeat_thoughts = len(trace.snapshot(strategy="MOMENTUM_DEMO", limit=50))
        if heartbeat_thoughts >= 1:
            break

    assert heartbeat_thoughts >= 1, (
        "DEMO cold-boot liveness broken: MOMENTUM_DEMO recorded no thoughts in "
        "8s wall-clock — the BOT THINKING strip would look dead on a fresh trial."
    )

    # The visual-only heartbeat must NOT have placed a trade (the P.61 bleed-stop).
    recent = await trades_repo.list_recent(limit=20)
    demo_rows = [t for t in recent if (t.signal_tags or []) and any(
        isinstance(tag, str) and tag == "strat:MOMENTUM_DEMO" for tag in t.signal_tags
    )]
    assert not demo_rows, (
        "MOMENTUM_DEMO placed a trade — it must be visual-only after P.61 "
        f"(found {len(demo_rows)} MOMENTUM_DEMO trade rows)."
    )
