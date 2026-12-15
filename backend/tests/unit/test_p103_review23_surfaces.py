"""P.103 round 23 — surfaces, the feed and the drawdown loop after review round 2.

surfaces#0: the failed-switch-back text said an open position "keeps its
stop and target orders at the broker"; an intraday bracket's legs expire at
the close and a resting entry order can fill. DEMO's positions are virtual.
surfaces#1: KILL's 503 said the engine is not running during every normal
rebuild, and the kill switch was stored only after the new engine had begun
ticking.
surfaces#2: the feed payload now says why the stream is not judged.
surfaces#3: the unknown-tier notes say the override pauses the throttle.
feed#2: a carried stream end in the future is clamped to now, not dropped.
claims#3: the drawdown loop's overrides are honoured only under pytest.
feed#0 / tests#3 and feed#1 / tests#5: the loop's re-check after a skipped
run, and soft_restart's capture of the stream record, are now observed in a
running app, not grepped.

Tests named ``test_pin_`` pass on the round-22 code too and hold its
behaviour in place; every other test fails on the round-22 code.
"""
from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import app.api.strategies as strategies_mod
import app.modules.risk.drawdown_throttle as dt
from app.api import mode as mode_mod
from tests.unit.test_mode_switch_contract import _ES, _Alp, _Audit, _acct, _req
from tests.unit.test_p501_review13_sleeves import _CopyRepo
from tests.unit.test_p501_review15_sleeves import _tom_req
from tests.unit.test_p501_review16_sleeves import _state_of
from tests.unit.test_p501_review20_loops import _keyless_app
from tests.unit.test_p501_review22_surfaces import (
    LEGACY,
    PRELOCK,
    THROTTLE,
    _lock,
    _unlock,
)


@pytest.fixture(autouse=True)
def fresh_locks(monkeypatch) -> None:
    monkeypatch.setattr(dt, "THROTTLE_STATE_LOCK", asyncio.Lock(), raising=True)
    monkeypatch.setattr(strategies_mod, "_SLEEVE_OP_LOCK", asyncio.Lock(), raising=True)


# ─────────────── surfaces#0: what a failed switch back leaves ───────────────


async def _failed_switch_back(monkeypatch, old_mode, new_mode):
    from app.api import settings as settings_mod

    async def _soft_restart(request):
        return {"ok": False, "rebuilt": False, "reason": "broker unreachable"}

    monkeypatch.setattr(settings_mod, "soft_restart", _soft_restart)
    monkeypatch.setattr(settings_mod, "resolve_trading_credentials",
                        lambda s, m: SimpleNamespace(present=True))
    audit = _Audit()
    state = SimpleNamespace(
        settings=SimpleNamespace(mode=old_mode), engine_state_repo=_ES(),
        audit_logger=audit, alpaca=_Alp(_acct()), live_lock=None,
    )
    with pytest.raises(HTTPException) as ei:
        await mode_mod._switch_mode(_req(state), new_mode)
    note = next(p for a, p in audit.rows if a == "MODE_SWITCH_REVERT_FAILED")["note"]
    return str(ei.value.detail), note


@pytest.mark.asyncio
async def test_a_failed_switch_back_says_intraday_stops_expire_and_entries_can_fill(monkeypatch):
    """LIVE -> PAPER, both rebuilds fail. Round 22 said any open position
    keeps its stop and target orders at the broker; an intraday bracket's
    legs are day orders that expire at the close, and with the engine down
    nothing closes the position or cancels a resting entry order."""
    detail, note = await _failed_switch_back(monkeypatch, "LIVE", "PAPER")
    for text in (detail, note):
        assert "nothing is trading" in text
        assert "KILL" in text and "daily-loss breaker" in text
        assert "expire at the close" in text
        assert "entry order still resting there can fill" in text
        assert "cancel open orders at your broker" in text
        assert "relaunch the app now" in text.lower()


@pytest.mark.asyncio
async def test_a_failed_switch_back_from_demo_says_its_positions_are_virtual(monkeypatch):
    """DEMO -> PAPER, both rebuilds fail. DEMO's positions have no broker
    orders; round 22 told the operator to close positions at the broker."""
    detail, note = await _failed_switch_back(monkeypatch, "DEMO", "PAPER")
    for text in (detail, note):
        assert "nothing is trading" in text
        assert "virtual" in text
        assert "at your broker" not in text


# ─────────────── surfaces#1: KILL during a rebuild ───────────────


def _kill_req(**state_attrs):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        kill_switch=None, orchestrator=None, **state_attrs,
    )))


@pytest.mark.asyncio
@pytest.mark.parametrize("attrs", [
    {"soft_restart_in_progress": True},
    {"mode_switch_in_progress": 1},
], ids=["restart", "mode-switch"])
async def test_kill_during_a_rebuild_says_to_press_again(attrs):
    from app.api.control import kill

    with pytest.raises(HTTPException) as ei:
        await kill(_kill_req(**attrs))
    assert ei.value.status_code == 503
    detail = str(ei.value.detail)
    assert detail.startswith("kill_switch not wired")
    assert "rebuilding the engine" in detail
    assert "Press KILL again" in detail
    assert "the engine is not running" not in detail


@pytest.mark.asyncio
async def test_pin_kill_with_no_rebuild_still_says_the_engine_is_not_running():
    from app.api.control import kill

    with pytest.raises(HTTPException) as ei:
        await kill(_kill_req(soft_restart_in_progress=False, mode_switch_in_progress=0))
    assert "the engine is not running" in str(ei.value.detail)
    assert "Relaunch the app" in str(ei.value.detail)


# ─────────────── surfaces#2: why the stream is not judged ───────────────


@pytest.mark.parametrize("in_rth,why", [(True, "opening_minutes"), (False, "market_closed")])
def test_the_feed_payload_says_why_the_stream_is_not_judged(monkeypatch, in_rth, why):
    """A row written in the open's first 10 minutes is IN market hours; the
    payload now says so (the feed row read 'outside market hours')."""
    import app.api.health as health
    from app.modules.market_data.alpaca_client import AlpacaClient

    monkeypatch.setattr(health, "core_feed_state", lambda state, now: (None, None, 3))
    monkeypatch.setattr(health, "core_rest_rescue", lambda state, now: (0, 0, None))
    monkeypatch.setattr(health, "core_stream_judged", lambda now: False)
    monkeypatch.setattr(AlpacaClient, "_in_rth", staticmethod(lambda now=None: in_rth))
    state = SimpleNamespace(market_data=SimpleNamespace(newest_stream_bar_end=lambda: None))
    payload = health.feed_audit_payload(
        state, datetime.now(UTC), bar_age_s=5, data_source="live",
    )
    assert payload["core_stream_stopped"] is None
    assert "only judged in market hours" in payload["note"]
    assert payload["stream_not_judged"] == why


# ─────────────── surfaces#3: the override's side effect is named ───────────────


@pytest.mark.asyncio
async def test_the_unknown_tier_unlock_note_says_the_override_pauses_the_throttle():
    """The remedy round 22 named (the drawdown override) also pauses every
    tier of the throttle, the kill tier included, for 30 minutes; the note
    now says so."""
    repo = _CopyRepo({})
    _tom, req = _tom_req(0.08, repo, "PAPER")
    await _lock(req, 0.06)
    repo.data[THROTTLE] = _state_of("PAPER", LEGACY, {})
    out = await _unlock(req)
    note = out["note"]
    assert "clear that tier with the drawdown override" in note
    assert "pauses the drawdown throttle" in note
    assert "the kill tier included" in note
    assert "30 minutes" in note


@pytest.mark.asyncio
async def test_the_unknown_tier_refusal_says_the_override_pauses_the_throttle():
    repo = _CopyRepo({
        THROTTLE: _state_of("PAPER", LEGACY, {"TOM": 0.05, "OTHER": 0.08}),
        PRELOCK: {"TOM": "not-a-number"},
    })
    _tom, req = _tom_req(0.04, repo, "PAPER")
    with pytest.raises(HTTPException) as ei:
        await _unlock(req)
    detail = str(ei.value.detail)
    assert "drawdown override" in detail
    assert "pauses the drawdown throttle" in detail
    assert "the kill tier included" in detail


# ─────────────── feed#2: a future stream end is clamped, not dropped ───────────────


def test_a_carried_end_in_the_future_counts_as_now():
    """A PC clock a few minutes behind the exchange makes every real stream
    end look 'in the future'. Round 22 dropped such an end and kept the
    symbol's old watch time, so a rebuild read a live stream as silent since
    the open (a false DATA_FEED_DEGRADED). It is now clamped to now."""
    from app.modules.market_data.aggregator import MarketData

    md = MarketData(alpaca=SimpleNamespace(on_bar=lambda fn: None),
                    yfinance=SimpleNamespace(), flexis=SimpleNamespace())
    before = datetime.now(UTC)
    md.adopt_stream_history(
        {"SPY": before + timedelta(minutes=5), "QQQ": before - timedelta(minutes=2)},
        {"SPY": before - timedelta(hours=1)},
    )
    after = datetime.now(UTC)
    assert before <= md._ws_stream_end["SPY"] <= after
    assert md._ws_stream_end["QQQ"] == before - timedelta(minutes=2)
    assert md._ws_watch_since["SPY"] == before - timedelta(hours=1)


# ─────────────── claims#3: the loop overrides are test-only ───────────────


def test_the_drawdown_loop_overrides_are_ignored_outside_pytest(monkeypatch):
    """A shorter interval also shortens recovery (five healthy evaluations),
    so a variable left in the environment of a real launch would loosen the
    throttle. Outside pytest the default is kept."""
    import app.paths as paths

    monkeypatch.setattr(paths, "_running_under_pytest", lambda: False)
    assert dt.loop_seconds_override("0.2", default=300.0) == 300.0


def test_pin_the_drawdown_loop_overrides_still_work_under_pytest():
    assert dt.loop_seconds_override("0.2", default=300.0) == pytest.approx(0.2)


# ─────────────── boots: a keyless DEMO app, nothing real read or sent ───────────────


@pytest.mark.asyncio
@pytest.mark.timeout(240)
async def test_a_restart_wires_kill_before_the_new_engine_ticks_and_captures_the_old_feed(
    monkeypatch, tmp_path, no_real_side_effects,
):
    """A real keyless DEMO boot, then an in-app Restart.

    surfaces#1: when the new orchestrator starts (its loop ticks at once),
    app.state.kill_switch is already its kill switch. Round 22 stored it
    after the baseline re-warm and the event-router start, so a KILL in
    that window answered 503 while the new engine was ticking.

    tests#5: the stream-record capture runs during the Restart and sees
    the OLD MarketData, before the teardown replaces it (round 22 checked
    only that the call's text appears in the source)."""
    from app.api import settings as settings_mod
    from app.lifespan import lifespan as lifespan_cm
    from app.modules.strategies import orchestrator as orch_mod

    monkeypatch.setenv("TRA_EQUITY_WRITER_BOOT_DELAY_S", "0")
    app = await _keyless_app(monkeypatch, tmp_path, mode_env=None)
    async with lifespan_cm(app):
        old_md = app.state.market_data
        assert old_md is not None
        wired_at_start: list[bool] = []
        saw_old_md: list[bool] = []
        _start = orch_mod.StrategyOrchestrator.start

        async def _spy_start(self, *a, **k):
            wired_at_start.append(app.state.kill_switch is not None
                                  and app.state.kill_switch is self.kill)
            return await _start(self, *a, **k)

        _capture = settings_mod._capture_stream_record

        def _spy_capture(state):
            saw_old_md.append(state.market_data is old_md)
            return _capture(state)

        monkeypatch.setattr(orch_mod.StrategyOrchestrator, "start", _spy_start)
        monkeypatch.setattr(settings_mod, "_capture_stream_record", _spy_capture)
        out = await settings_mod.soft_restart(SimpleNamespace(app=app))
        assert out.get("rebuilt") is True, out
        assert app.state.market_data is not old_md
    assert wired_at_start == [True]
    assert saw_old_md == [True]


@pytest.mark.asyncio
@pytest.mark.timeout(180)
async def test_pin_the_loop_rechecks_quickly_after_a_skipped_run(monkeypatch, tmp_path, no_real_side_effects):
    """feed#0 / tests#3 — the loop's normal interval is long (60 s); the
    re-check after a run skipped for a rebuild is shortened to 0.2 s. While
    a mode switch is marked in progress the loop evaluates again and again
    within a few seconds. If the loop ignored the step's sleep it would wait
    the full 60 s after the first skip (round 22's booted test ran the loop
    at 0.2 s, so it could not tell)."""
    from app.lifespan import lifespan as lifespan_cm

    monkeypatch.setenv("TRA_EQUITY_WRITER_BOOT_DELAY_S", "0")
    monkeypatch.setenv("TRA_DRAWDOWN_BOOT_DELAY_S", "1.0")
    monkeypatch.setenv("TRA_DRAWDOWN_INTERVAL_S", "60")
    monkeypatch.setattr(dt, "REBUILD_RECHECK_S", 0.2)
    app = await _keyless_app(monkeypatch, tmp_path, mode_env=None)
    async with lifespan_cm(app):
        app.state.mode_switch_in_progress = 1
        thr = app.state.drawdown_throttle
        kinds: list[str] = []
        _run_once = thr.run_once

        async def _counted(*a, **k):
            d = await _run_once(*a, **k)
            kinds.append(getattr(d, "kind", None))
            return d

        thr.run_once = _counted
        end = time.monotonic() + 6.0
        while time.monotonic() < end and len(kinds) < 3:
            await asyncio.sleep(0.05)
        app.state.mode_switch_in_progress = 0
    assert len(kinds) >= 3, kinds
    assert set(kinds) == {"SKIPPED_REBUILD"}
