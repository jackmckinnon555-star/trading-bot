"""P.53 — soft_restart registers the FULL strategy suite + mode-switch
guards.

Before P.53, soft_restart hardcoded 2 strategies (vs lifespan's ~10) —
any runtime mode switch left a near-empty engine ("only MOMENTUM_DEMO
runs"), and a keyless PAPER/LIVE switch silently persisted the new mode
over a dead engine.
"""
from __future__ import annotations

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient


async def _mk_app(tmp_path, monkeypatch, *, mode: str, key: str = "", secret: str = ""):
    monkeypatch.setenv("ALPACA_KEY", key)
    monkeypatch.setenv("ALPACA_SECRET", secret)
    monkeypatch.setenv("MODE", mode)
    monkeypatch.setenv("DEMO_REPLAY_LOOP", "0")
    monkeypatch.delenv("TRA_BUILTIN_ALPACA_DATA_KEY", raising=False)
    monkeypatch.delenv("TRA_BUILTIN_ALPACA_DATA_SECRET", raising=False)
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
        alpaca_key=key,
        alpaca_secret=secret,
        mode=mode,
        demo_replay_loop=False,
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'app.db'}",
    )
    return app


@pytest_asyncio.fixture
async def app_demo_keyless(monkeypatch, tmp_path):
    app = await _mk_app(tmp_path, monkeypatch, mode="DEMO")
    from app.lifespan import lifespan as lifespan_cm

    async with lifespan_cm(app):
        yield app


@pytest_asyncio.fixture
async def app_paper_fake_creds(monkeypatch, tmp_path):
    app = await _mk_app(
        tmp_path, monkeypatch, mode="PAPER",
        key="PKFAKEFAKEFAKEFAKE", secret="fakesecretfakesecretfakesecret",
    )
    from app.lifespan import lifespan as lifespan_cm

    async with lifespan_cm(app):
        yield app


EXPECTED_PAPER_IDS = {
    # P.60.A — MOMENTUM_BASELINE consolidated away; P.84 — MOMENTUM_V2
    # retired (fix-or-cut rule executed).
    "CALENDAR_SEASONALITY",
    "PAIRS_STAT_ARB",
    "ORB_BREAKOUT",
    "SMALL_CAP_RUNNER",
    "HELLO_WORLD",
    # LLM_EVENT registers only when anthropic + event_router resolve —
    # capability-gated, asserted separately when keys exist.
    # P.77.B4 — EARNINGS_SHORT_VOL is likewise capability-gated on a real
    # (enabled) Finnhub key; keyless it lands in report.skipped as
    # blocked-visible instead of registering as silent dead weight.
}


@pytest.mark.asyncio
async def test_soft_restart_paper_registers_full_suite(app_paper_fake_creds):
    """The drift killer: a runtime restart in PAPER must register the
    SAME suite lifespan does, all enabled (paper bypass), tagged with
    the user credential origin."""
    transport = ASGITransport(app=app_paper_fake_creds)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.post("/api/control/restart")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["rebuilt"] is True
    assert body["credential_origin"] == "user"
    registered = set(body["strategies"])
    assert EXPECTED_PAPER_IDS <= registered
    assert "MOMENTUM_DEMO" not in registered  # DEMO-only heartbeat
    # PAPER bypass: every registered strategy enabled — EXCEPT the ones
    # held back for a STRUCTURAL reason, which the bypass deliberately
    # does not override. P.98 E — DELIBERATE UPDATE: ORB_SIP joins that
    # set. It registers in every mode (visible in the roster with an
    # honest reason) and is never ENABLED in the primary, because the
    # $10k validation book is deliberately its only evidence path.
    assert set(body["enabled"]) == registered - {"ORB_SIP"}
    assert "ORB_SIP" in registered
    # The rebuilt executor carries the mode tag (V2 drift fix).
    assert app_paper_fake_creds.state.executor.mode == "PAPER"
    # Engine alias + orchestrator both repointed.
    assert app_paper_fake_creds.state.orchestrator is not None
    assert (
        app_paper_fake_creds.state.engine
        is app_paper_fake_creds.state.orchestrator
    )
    # P.54 — the baseline runner must be rewired onto FRESH strategy
    # instances + market_data (it used to keep ticking stale strategies
    # against a STOPPED feed, corrupting the comparison books).
    # P.97 A4 — DELIBERATE INVERSION of the original pin: the baseline
    # runner now gets its OWN instances (never the orchestrator's slot
    # objects — sharing them let the baseline burn the real book's
    # one-shot budgets), each stamped engine_scope="baseline".
    br = getattr(app_paper_fake_creds.state, "baseline_runner", None)
    if br is not None:
        assert br.market_data is app_paper_fake_creds.state.market_data
        # P.97 post-ship audit — the DemoBroker's own market_data is re-pointed
        # too (it marks virtual orders to REAL prices from it).
        _brk = getattr(br, "broker", None)
        if _brk is not None and hasattr(_brk, "market_data"):
            assert _brk.market_data is app_paper_fake_creds.state.market_data
        assert br.strategies, "baseline runner has no strategies"
        primary_instances = {
            id(slot.strategy)
            for slot in app_paper_fake_creds.state.orchestrator.slots.values()
        }
        for s in br.strategies:
            assert id(s) not in primary_instances, (
                f"{s.id} is SHARED between the engines after soft_restart "
                "(P.97 A4 regression)"
            )
            assert getattr(s, "engine_scope", "") == "baseline", s.id
    # P.54 — the pairs rescan hook fired for the new PAIRS instance.
    assert getattr(
        app_paper_fake_creds.state, "_pairs_rescan_task", None
    ) is not None
    # P.61 — the conviction gate must survive the rebuild and be wired onto
    # the NEW orchestrator (else every unproven strategy would resume trading
    # full primary capital after a restart — the exact bleed P.61 stops).
    gate = getattr(app_paper_fake_creds.state, "conviction_gate", None)
    assert gate is not None
    assert (
        app_paper_fake_creds.state.orchestrator.conviction_gate is gate
    ), "rebuilt orchestrator lost the conviction gate"
    # P.73 — the real-price cutover clears the noise-proven seed; the P.76
    # start-unlocked seed then re-populates it with every SCORED registered
    # strategy (UNLOCKED — trading paper capital on probation, never falsely
    # "PROVEN"). The invariant this test guards is that the gate survives the
    # rebuild wired onto the NEW orchestrator with exactly the seeded set —
    # never a stale pre-restart set, and (P.77.B4) never a capability-skipped
    # strategy (EARNINGS_SHORT_VOL keyless is not in slots, so it can't be
    # seeded/unlocked).
    from app.modules.strategies.base import is_scored_strategy

    scored_slots = {
        sid
        for sid in app_paper_fake_creds.state.orchestrator.slots
        if is_scored_strategy(sid)
    }
    assert gate.proven == scored_slots
    assert "EARNINGS_SHORT_VOL" not in gate.proven  # skipped -> never seeded
    assert gate.is_proven("PAIRS_STAT_ARB")  # seeded UNLOCKED (holds capital)
    assert gate.is_proven("SMALL_CAP_RUNNER")  # P.84 — MOMENTUM_V2 retired


@pytest.mark.asyncio
async def test_keyless_paper_switch_409_and_mode_unchanged(app_demo_keyless):
    """No user key + no builtin (pytest guard) → the PAPER switch must
    fail LOUDLY and leave the mode untouched (was: silent dead engine)."""
    transport = ASGITransport(app=app_demo_keyless)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.post("/api/mode/paper")
        assert r.status_code == 409
        assert "Alpaca" in r.json()["detail"]
        # Mode unchanged — both in memory and via the API.
        g = await c.get("/api/mode")
    assert app_demo_keyless.state.settings.mode == "DEMO"
    assert g.json()["current"] == "DEMO"


@pytest.mark.asyncio
async def test_keyless_paper_switch_succeeds_via_builtin(
    monkeypatch, tmp_path
):
    """With the built-in key present (env in tests), a keyless operator
    CAN switch to PAPER — the app's connected paper account powers it."""
    app = await _mk_app(tmp_path, monkeypatch, mode="DEMO")
    # AFTER _mk_app (which clears them for the keyless-guard tests):
    # the builtin key resolution happens at switch time.
    monkeypatch.setenv("TRA_BUILTIN_ALPACA_DATA_KEY", "PKBUILTINFAKEFAKE")
    monkeypatch.setenv(
        "TRA_BUILTIN_ALPACA_DATA_SECRET", "builtinsecretbuiltinsecret"
    )
    from app.lifespan import lifespan as lifespan_cm

    async with lifespan_cm(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://t") as c:
            r = await c.post("/api/mode/paper")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["new_mode"] == "PAPER"
        assert body["rebuild"]["credential_origin"] == "builtin"
        # Built-in key is paper-only: paper forced regardless of prefs.
        assert body["rebuild"]["alpaca_paper"] is True
        assert app.state.settings.mode == "PAPER"


@pytest.mark.asyncio
async def test_live_switch_without_user_key_409(monkeypatch, tmp_path):
    """LIVE never falls back to the built-in key."""
    monkeypatch.setenv("TRA_BUILTIN_ALPACA_DATA_KEY", "PKBUILTINFAKEFAKE")
    monkeypatch.setenv(
        "TRA_BUILTIN_ALPACA_DATA_SECRET", "builtinsecretbuiltinsecret"
    )
    # LIVE also requires the live-trading lock; the credential guard in
    # _switch_mode fires only after /api/mode/live's blocker check, so
    # exercise the guard directly.
    from types import SimpleNamespace

    from fastapi import HTTPException

    from app.api.mode import _switch_mode

    app_state = SimpleNamespace(
        settings=SimpleNamespace(mode="PAPER", alpaca_key="", alpaca_secret=""),
        engine_state_repo=None,
        audit_logger=None,
    )
    request = SimpleNamespace(app=SimpleNamespace(state=app_state))
    with pytest.raises(HTTPException) as exc:
        await _switch_mode(request, "LIVE")
    assert exc.value.status_code == 409
    assert "paper-only" in exc.value.detail
    assert app_state.settings.mode == "PAPER"
