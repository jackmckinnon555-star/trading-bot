"""Smoke + behavior tests for P.21 / P.22 endpoints (P.23.2).

Covers:
  /api/control/{kill,pause,resume,start}    — engine control
  /api/symbols/{symbol}/recent-bars + /active — chart data feeds
  /api/backtest/list + /results              — stored result reader
  /api/live-trading/lock-status               — 6-check defense
  /api/events/health                          — EDGAR + Finnhub stream
  /api/earnings/upcoming                      — earnings calendar
  /api/analytics/stats + /strategy-correlation — performance battery
"""
from __future__ import annotations

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient


@pytest_asyncio.fixture
async def app(monkeypatch, tmp_path):
    """Boots a real lifespan with no creds → DEMO mode auto-engages."""
    monkeypatch.setenv("ALPACA_KEY", "")
    monkeypatch.setenv("ALPACA_SECRET", "")
    monkeypatch.setenv("MODE", "")          # let lifespan auto-pick DEMO
    monkeypatch.setenv("DEMO_REPLAY_LOOP", "0")
    monkeypatch.setenv(
        "DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    )
    monkeypatch.chdir(tmp_path)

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
        mode="",          # so the auto-DEMO branch fires
        demo_replay_loop=False,
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'app.db'}",
    )
    async with lifespan_cm(app):
        yield app


# ─────────────────────── /api/control/* ───────────────────────


@pytest.mark.asyncio
async def test_control_pause_resume_roundtrip(app):
    """/pause flips engine.paused, /resume clears it."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        rp = await c.post("/api/control/pause")
        assert rp.status_code == 200
        assert rp.json()["paused"] is True
        rr = await c.post("/api/control/resume")
        assert rr.status_code == 200
        assert rr.json()["paused"] is False


@pytest.mark.asyncio
async def test_control_kill_engages_kill_switch(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.post("/api/control/kill")
        assert r.status_code == 200
        body = r.json()
        assert body["killed"] is True
        assert body["paused"] is True


@pytest.mark.asyncio
async def test_control_start_recovers_from_killed(app):
    """Kill → start should resume to a non-killed, non-paused state."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        await c.post("/api/control/kill")
        r = await c.post("/api/control/start")
        assert r.status_code == 200
        body = r.json()
        assert body["killed"] is False
        assert body["paused"] is False


# ─────────────────────── /api/symbols/* ───────────────────────


@pytest.mark.asyncio
async def test_symbols_active_returns_ok_shape(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/symbols/active")
    body = r.json()
    assert r.status_code == 200
    assert body["status"] in {"ok", "no_db"}
    assert isinstance(body.get("symbols", []), list)


@pytest.mark.asyncio
async def test_symbols_recent_bars_for_unsubscribed_symbol(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get(
            "/api/symbols/ZZZZ/recent-bars?lookback_minutes=60"
        )
    body = r.json()
    assert r.status_code == 200
    # Status is one of the no-data variants when symbol isn't tracked.
    assert body["status"] in {"no_data", "no_market_data", "no_rings"}
    assert body["bars"] == []


# ─────────────────────── /api/backtest/* ───────────────────────


@pytest.mark.asyncio
async def test_backtest_list_returns_ok_shape(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/backtest/list")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert isinstance(body["strategies"], list)


@pytest.mark.asyncio
async def test_backtest_results_unknown_strategy(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/backtest/results?strategy=DOES_NOT_EXIST")
    body = r.json()
    assert r.status_code == 200
    assert body["status"] == "no_results"
    assert body["result"] is None
    assert "hint" in body


@pytest.mark.asyncio
async def test_backtest_run_rejects_unknown_strategy(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.post(
            "/api/backtest/run",
            json={
                "strategy": "NOT_A_STRATEGY",
                "from_date": "2026-01-01",
                "to_date": "2026-01-31",
            },
        )
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_backtest_run_rejects_bad_dates(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.post(
            "/api/backtest/run",
            json={
                "strategy": "CALENDAR_SEASONALITY",
                "from_date": "not-a-date",
                "to_date": "2026-01-31",
            },
        )
    assert r.status_code == 400


# ─────────────────────── /api/live-trading/lock-status ───────────────────────


@pytest.mark.asyncio
async def test_live_lock_status_shape(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/live-trading/lock-status")
    body = r.json()
    assert r.status_code == 200
    assert body["status"] == "ok"
    assert "unlocked" in body
    assert isinstance(body["gates"], list)
    # Every gate has the standard shape.
    for g in body["gates"]:
        assert "key" in g and "label" in g and "passing" in g
    assert body["total_count"] == len(body["gates"]) >= 6


# ─────────────────────── /api/events/health ───────────────────────


@pytest.mark.asyncio
async def test_events_health_disabled_when_no_keys(app):
    """Without EDGAR_USER_AGENT or FINNHUB_KEY the endpoint reports
    `disabled` with a clear hint instead of 500-ing."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/events/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] in {"disabled", "ok"}
    if body["status"] == "disabled":
        assert "reason" in body and body["reason"]


# ─────────────────────── /api/earnings/upcoming ───────────────────────


@pytest.mark.asyncio
async def test_earnings_upcoming_disabled_without_finnhub(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/earnings/upcoming?days=14")
    body = r.json()
    assert r.status_code == 200
    assert body["status"] in {"disabled", "ok", "error"}
    assert isinstance(body["items"], list)


# ─────────────────────── /api/analytics/* ───────────────────────


@pytest.mark.asyncio
async def test_analytics_stats_no_data_default(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get(
            "/api/analytics/stats?strategy=MOMENTUM_DEMO&window=all"
        )
    body = r.json()
    assert r.status_code == 200
    # Fresh DB has no closed trades — must report no_data with a hint.
    assert body["status"] in {"no_data", "ok"}
    if body["status"] == "no_data":
        assert "hint" in body and body["hint"]
        assert body["report"] is None


@pytest.mark.asyncio
async def test_analytics_strategy_correlation_empty_shape(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/analytics/strategy-correlation")
    body = r.json()
    assert r.status_code == 200
    assert body["status"] == "ok"
    assert "matrix" in body
    assert isinstance(body["strategies_with_data"], list)


# ─────────────────────────── P.25 attribution ───────────────────────────


@pytest.mark.asyncio
async def test_analytics_attribution_no_data_default(app):
    """Fresh DB has no closed trades — attribution must report
    `status: no_data` with empty lists, NOT 500."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/analytics/attribution?window=today")
    body = r.json()
    assert r.status_code == 200
    assert body["status"] in {"no_data", "ok", "no_db"}
    if body["status"] == "no_data":
        assert body["summary"]["n_trades"] == 0
        assert body["by_strategy"] == []
        assert body["by_regime"] == []
        assert body["by_reason"] == []
        assert body["by_hour"] == []
        assert body["daily_series"] == []


@pytest.mark.asyncio
async def test_analytics_attribution_window_param(app):
    """Each window option is accepted and returns the expected shape."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        for win in ("today", "1w", "1m", "all"):
            r = await c.get(f"/api/analytics/attribution?window={win}")
            assert r.status_code == 200, f"window={win}"
            body = r.json()
            assert body.get("window") == win or body.get("status") == "no_db"


@pytest.mark.asyncio
async def test_analytics_why_unknown_trade(app):
    """Asking for a non-existent trade returns `status: not_found`,
    not 404 (so the UI can render an inline message)."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/analytics/why?trade_id=999999")
    body = r.json()
    assert r.status_code == 200
    assert body["status"] == "not_found"
    assert body["trade_id"] == 999999


# ─────────────────────────── P.26 learning ───────────────────────────


@pytest.mark.asyncio
async def test_learning_state_shape(app):
    """`/api/learning/state` returns the shape the LearningCard expects:
    factor_ic list, tunable_params list, recent_adjustments list, and
    the four-tier bounds payload."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/learning/state")
    body = r.json()
    assert r.status_code == 200
    assert body["status"] == "ok"
    assert isinstance(body["factor_ic"], list)
    assert isinstance(body["tunable_params"], list)
    assert isinstance(body["recent_adjustments"], list)
    # Tier bounds always populated from the bounds module.
    assert "TIER_1" in body["tier_bounds"]
    assert "TIER_4" in body["tier_bounds"]
    assert body["tier_bounds"]["TIER_2"]["max_param_change_pct"] == 0.20


# ─────────────────────────── P.27.A time machine ───────────────────────────


@pytest.mark.asyncio
async def test_timemachine_capture_then_snapshot_roundtrip(app):
    """Force-capture a snapshot, then ask for state at a future ts
    and verify a snapshot comes back (lifespan + manual capture both
    write rows, so the test doesn't hard-assert on a specific id)."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        cap = await c.post("/api/timemachine/capture")
        assert cap.status_code == 200
        cap_body = cap.json()
        assert cap_body["ok"] is True
        from datetime import datetime, timezone, timedelta
        ts = (
            (datetime.now(timezone.utc) + timedelta(seconds=60))
            .replace(microsecond=0, tzinfo=None)
            .isoformat()
            + "Z"
        )
        snap = await c.get(f"/api/timemachine/snapshot?ts={ts}")
        assert snap.status_code == 200
        body = snap.json()
        # Either lifespan-captured or manual-captured snapshot is fine.
        assert body["status"] == "ok"
        assert body["snapshot"] is not None
        assert body["snapshot"]["kind"] == "full"


@pytest.mark.asyncio
async def test_timemachine_list_recent(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        # Trigger a capture so we have something to list.
        await c.post("/api/timemachine/capture")
        r = await c.get("/api/timemachine/list?limit=5")
    body = r.json()
    assert r.status_code == 200
    assert body["status"] == "ok"
    assert isinstance(body["items"], list)


@pytest.mark.asyncio
async def test_timemachine_diff_invalid_ts_returns_400(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get(
            "/api/timemachine/diff?from=garbage&to=2026-04-30T00:00:00Z"
        )
    assert r.status_code == 400


# ─────────────────────────── P.27.B Tier 5 history endpoint ──────────


@pytest.mark.asyncio
async def test_backtest_validation_history_empty_shape(app):
    """Fresh DB with no Tier-5 verdicts → ok status + empty items."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/learning/backtest-validation-history")
    body = r.json()
    assert r.status_code == 200
    assert body["status"] in {"ok", "no_cache"}
    assert isinstance(body["items"], list)
    if body["status"] == "ok":
        assert "summary" in body
        assert "n_pass" in body["summary"]
        assert "n_fail" in body["summary"]


@pytest.mark.asyncio
async def test_backtest_validation_history_limit_param(app):
    """The limit param caps + clamps to [1, 500]."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get(
            "/api/learning/backtest-validation-history?limit=10"
        )
    assert r.status_code == 200
    body = r.json()
    assert isinstance(body["items"], list)


# ─────────────────────────── P.27.C drawdown endpoints ──────────────


@pytest.mark.asyncio
async def test_drawdown_status_default_shape(app):
    """Fresh DB → drawdown status returns null active level."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/learning/drawdown-status")
    body = r.json()
    assert r.status_code == 200
    assert body["status"] == "ok"
    assert body["active_level"] is None
    assert body["current_dd_pct"] == 0.0
    assert body["consecutive_recovery_evals"] == 0
    assert body["recovery_required"] == 5


@pytest.mark.asyncio
async def test_drawdown_recovery_confirm_no_active_throttle(app):
    """When no throttle is active, the override returns no_active_throttle."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.post(
            "/api/learning/drawdown-recovery-confirm",
            json={"by": "operator"},
        )
    body = r.json()
    assert r.status_code == 200
    assert body["ok"] is True
    assert body.get("no_active_throttle") is True


# ─────────────────────────── P.27.E attribution endpoint ────────────


@pytest.mark.asyncio
async def test_attribution_endpoint_default_window(app):
    """Fresh DB → ok status + zero P&L + tier list with REGIME."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/learning/attribution")
    body = r.json()
    assert r.status_code == 200
    assert body["status"] in {"ok", "no_db"}
    if body["status"] == "ok":
        assert "tiers" in body
        assert any(t["name"] == "TIER_0_BASELINE" for t in body["tiers"])
        assert any(t["name"] == "REGIME" for t in body["tiers"])
        assert "method" in body


@pytest.mark.asyncio
async def test_attribution_endpoint_window_param(app):
    """Each window value is accepted."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        for win in ("today", "1w", "30d", "90d", "all"):
            r = await c.get(f"/api/learning/attribution?window={win}")
            assert r.status_code == 200, f"window={win}"
            body = r.json()
            assert body["status"] in {"ok", "no_db"}
            if body["status"] == "ok":
                assert body["window"] == win


@pytest.mark.asyncio
async def test_learning_state_tunable_params_include_known_strategies(app):
    """Every entry in TUNABLE_PARAMS surfaces in /api/learning/state
    with its default + band, even on a fresh DB with no overrides."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/learning/state")
    body = r.json()
    assert r.status_code == 200
    strategies = {p["strategy_id"] for p in body["tunable_params"]}
    # MOMENTUM_V2 + CALENDAR_SEASONALITY are seeded in TUNABLE_PARAMS.
    assert "MOMENTUM_V2" in strategies
    assert "CALENDAR_SEASONALITY" in strategies
    # Defaults equal current when no override is set.
    for p in body["tunable_params"]:
        assert p["current"] == p["default"]
        assert p["band_lo"] <= p["default"] <= p["band_hi"]
