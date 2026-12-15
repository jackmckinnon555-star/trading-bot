"""P.103 round 22 — surfaces after the round-21 review.

money-other#0 / surfaces#1 / claims#1: MODE_SWITCH_FAILED (rendered "back on
<old mode>") was written even when the switch back failed too. It now
carries ``revert_ok``.

surfaces#3: an unlock under a stored tier this mode's ladder does not know,
with the pre-lock value kept on record, ended with a dangling "Do this before
re-locking" and named no way to restore. It now names the drawdown override
and then a second unlock (which restores it).

surfaces#6: the unlock refusal over an unusable pre-lock record still called
an unknown tier's snapshot "the sleeve the drawdown throttle will restore it
to" and promised its recovery; it now says the tier never recovers and names
the override.

feed#0 / claims#2 / tests#1: soft_restart carried a DEMO MarketData's bars
(DemoBroker: REST, replay or synthetic) into a PAPER/LIVE rebuild as the
websocket stream's record, and the capture had only a source-text test. It
now captures only a real broker's stream record, and a carried end later
than now is dropped.

Tests named "control" pass on the round-21 code too.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException

import app.api.strategies as strategies_mod
import app.modules.risk.drawdown_throttle as dt
from app.api import mode as mode_mod
from app.api.strategies import SleeveLockIn, lock_sleeve, unlock_sleeve
from tests.unit.test_mode_switch_contract import (
    _ES,
    _Alp,
    _Audit,
    _acct,
    _req,
    _wire_settings_module,
)
from tests.unit.test_p501_review13_sleeves import _CopyRepo
from tests.unit.test_p501_review15_sleeves import _tom_req
from tests.unit.test_p501_review16_sleeves import _state_of

THROTTLE = "drawdown_throttle_state"
PRELOCK = "sleeve_operator_prelock"
LEGACY = "DRAWDOWN_THROTTLE_LEGACY_40PCT"


@pytest.fixture(autouse=True)
def fresh_locks(monkeypatch) -> None:
    monkeypatch.setattr(dt, "THROTTLE_STATE_LOCK", asyncio.Lock(), raising=True)
    monkeypatch.setattr(strategies_mod, "_SLEEVE_OP_LOCK", asyncio.Lock(), raising=True)


# ─────────────── the failed mode switch says whether it went back ───────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("revert", ["not_rebuilt", "raises"])
async def test_a_failed_switch_back_is_marked_on_the_failed_row(monkeypatch, revert):
    from app.api import settings as settings_mod

    calls: list = []

    async def _soft_restart(request):
        calls.append(request.app.state.settings.mode)
        if len(calls) == 1:
            return {"ok": False, "rebuilt": False, "reason": "no_credentials"}
        if revert == "raises":
            raise RuntimeError("broker unreachable")
        return {"ok": False, "rebuilt": False, "reason": "broker unreachable"}

    monkeypatch.setattr(settings_mod, "soft_restart", _soft_restart)
    monkeypatch.setattr(settings_mod, "resolve_trading_credentials",
                        lambda s, m: SimpleNamespace(present=True))
    audit = _Audit()
    state = SimpleNamespace(
        settings=SimpleNamespace(mode="PAPER"), engine_state_repo=_ES(),
        audit_logger=audit, alpaca=_Alp(_acct()), live_lock=None,
    )
    with pytest.raises(HTTPException):
        await mode_mod._switch_mode(_req(state), "LIVE")
    failed = next(p for a, p in audit.rows if a == "MODE_SWITCH_FAILED")
    assert failed["revert_ok"] is False


@pytest.mark.asyncio
async def test_a_switch_back_that_worked_is_marked_too(monkeypatch):
    """The pair's other half: the switch back rebuilt the old mode."""
    _wire_settings_module(
        monkeypatch,
        rebuild_results=[{"ok": False, "rebuilt": False, "reason": "boom"},
                         {"ok": True, "rebuilt": True}],
    )
    audit = _Audit()
    state = SimpleNamespace(
        settings=SimpleNamespace(mode="PAPER"), engine_state_repo=_ES(),
        audit_logger=audit, alpaca=_Alp(_acct()), live_lock=None,
    )
    with pytest.raises(HTTPException):
        await mode_mod._switch_mode(_req(state), "LIVE")
    failed = next(p for a, p in audit.rows if a == "MODE_SWITCH_FAILED")
    assert failed["revert_ok"] is True


# ─────────────── an unknown stored tier: the notes name the remedy ───────────────


async def _lock(req: Any, pct: float) -> dict[str, Any]:
    return await asyncio.wait_for(lock_sleeve("TOM", SleeveLockIn(sleeve_pct=pct), req), 5)


async def _unlock(req: Any) -> dict[str, Any]:
    return await asyncio.wait_for(unlock_sleeve("TOM", req), 5)


@pytest.mark.asyncio
@pytest.mark.parametrize("snap", [{}, None], ids=["empty-snapshot", "no-snapshot"])
async def test_an_unlock_under_an_unknown_tier_names_the_override_then_a_second_unlock(snap):
    """The reviewers' probe: PAPER, TOM locked at 0.06 (pre-lock 0.08), then
    the stored tier DRAWDOWN_THROTTLE_LEGACY_40PCT with no snapshot entry.
    The unlock keeps the pre-lock value on record. Before: the note named no
    remedy, and its last sentence ("Do this before re-locking …") referred
    to nothing. Now it names the override and a second unlock, and that
    remedy works: with the tier cleared, the second unlock restores 0.08."""
    repo = _CopyRepo({})
    tom, req = _tom_req(0.08, repo, "PAPER")
    await _lock(req, 0.06)
    st = _state_of("PAPER", LEGACY, snap or {})
    if snap is None:
        st.pop("pre_throttle_sleeves", None)
    repo.data[THROTTLE] = st

    out = await _unlock(req)

    note = out["note"]
    assert tom.sleeve_pct == pytest.approx(0.06)
    assert "clear that tier with the drawdown override" in note
    assert "/api/learning/drawdown-recovery-confirm" in note
    assert "then call unlock again" in note
    assert note.index("then call unlock again") < note.index("Do this before re-locking")

    repo.data[THROTTLE] = {**repo.data[THROTTLE], "active_level": None}
    again = await _unlock(req)
    assert tom.sleeve_pct == pytest.approx(0.08)
    assert again["restored"] is True


@pytest.mark.asyncio
async def test_an_unlock_whose_snapshot_was_rewritten_says_the_override_restores_it():
    """The unknown tier holds a snapshot entry for TOM (the released lock),
    rewritten to the pre-lock value: the override restores it."""
    repo = _CopyRepo({})
    tom, req = _tom_req(0.08, repo, "PAPER")
    await _lock(req, 0.06)
    repo.data[THROTTLE] = _state_of("PAPER", LEGACY, {"TOM": 0.06, "OTHER": 0.08})

    out = await _unlock(req)

    assert out["snapshot_rewritten"] is True
    assert "drawdown override" in out["note"]
    assert "this strategy's pre-lock value included" in out["note"]
    assert "Do this before re-locking" not in out["note"]


@pytest.mark.asyncio
async def test_the_unlock_refusal_under_an_unknown_tier_promises_no_recovery():
    """PAPER, stored tier DRAWDOWN_THROTTLE_LEGACY_40PCT with snapshot
    {TOM: 0.05}, TOM's saved pre-lock record not a number, no lock held.
    Before: the 409 called 0.05 'the sleeve the drawdown throttle will
    restore it to' and promised the tier's recovery (it never recovers)."""
    repo = _CopyRepo({
        THROTTLE: _state_of("PAPER", LEGACY, {"TOM": 0.05, "OTHER": 0.08}),
        PRELOCK: {"TOM": "not-a-number"},
    })
    _tom, req = _tom_req(0.04, repo, "PAPER")

    with pytest.raises(HTTPException) as ei:
        await _unlock(req)

    assert ei.value.status_code == 409
    detail = str(ei.value.detail)
    assert "the sleeve the drawdown throttle will restore it to" not in detail
    assert "when the tier recovers" not in detail
    assert f"({LEGACY})" in detail
    assert "drawdown override" in detail
    assert "0.0500" in detail


@pytest.mark.asyncio
async def test_control_the_refusal_under_a_known_tier_keeps_its_wording():
    repo = _CopyRepo({
        THROTTLE: _state_of("PAPER", "DRAWDOWN_THROTTLE_50PCT", {"TOM": 0.05, "OTHER": 0.08}),
        PRELOCK: {"TOM": "not-a-number"},
    })
    _tom, req = _tom_req(0.04, repo, "PAPER")
    with pytest.raises(HTTPException) as ei:
        await _unlock(req)
    detail = str(ei.value.detail)
    assert "the sleeve the drawdown throttle will restore it to" in detail
    assert "when the tier recovers" in detail


# ─────────────── the stream record carried across a rebuild ───────────────


class AlpacaClient:  # the health and capture checks key on the class NAME
    pass


class DemoBroker:
    pass


def _md(broker, end: datetime) -> SimpleNamespace:
    return SimpleNamespace(
        alpaca=broker,
        _ws_stream_end={"SPY": end},
        _ws_watch_since={"SPY": end - timedelta(hours=1)},
    )


def test_a_real_brokers_stream_record_is_captured():
    from app.api.settings import _capture_stream_record

    end = datetime(2026, 9, 22, 15, 0, tzinfo=UTC)
    state = SimpleNamespace(market_data=_md(AlpacaClient(), end))
    _capture_stream_record(state)
    assert state._prior_ws_stream[0] == {"SPY": end}


def test_a_demo_market_datas_bars_are_not_carried_as_a_stream_record():
    """DEMO -> PAPER/LIVE: DemoBroker bars are not a websocket stream. The
    earlier record is dropped too (it would be older than the DEMO spell)."""
    from app.api.settings import _capture_stream_record

    end = datetime(2026, 9, 22, 15, 0, tzinfo=UTC)
    state = SimpleNamespace(
        market_data=_md(DemoBroker(), end),
        _prior_ws_stream=({"SPY": end - timedelta(hours=3)}, {}),
    )
    _capture_stream_record(state)
    assert state._prior_ws_stream is None


def test_control_no_market_data_keeps_the_earlier_record():
    """An aborted earlier rebuild left no market data: the record it
    captured is kept for the next rebuild."""
    from app.api.settings import _capture_stream_record

    rec = ({"SPY": datetime(2026, 9, 22, 15, 0, tzinfo=UTC)}, {})
    state = SimpleNamespace(market_data=None, _prior_ws_stream=rec)
    _capture_stream_record(state)
    assert state._prior_ws_stream is rec


def test_soft_restart_uses_the_capture():
    import inspect

    import app.api.settings as settings_mod

    src = inspect.getsource(settings_mod._soft_restart_inner)
    assert "_capture_stream_record(state)" in src


def test_a_carried_end_later_than_now_is_not_adopted():
    from app.modules.market_data.aggregator import MarketData

    md = MarketData(alpaca=SimpleNamespace(on_bar=lambda fn: None), yfinance=SimpleNamespace(), flexis=SimpleNamespace())
    now = datetime.now(UTC)
    md.adopt_stream_history(
        {"SPY": now + timedelta(minutes=5), "QQQ": now - timedelta(minutes=2)},
        {"SPY": now - timedelta(hours=1)},
    )
    # P.103 round 23 (feed#2) — updated: the future end is clamped to now,
    # not dropped (dropping it kept the old watch time; a false feed alarm
    # on a slow clock). Still never later than the adoption.
    assert now <= md._ws_stream_end["SPY"] <= datetime.now(UTC)
    assert md._ws_stream_end["QQQ"] == now - timedelta(minutes=2)
    assert md._ws_watch_since["SPY"] == now - timedelta(hours=1)


# ─────────────── critic: a failed switch back is an emergency, not a pause ───────────────


@pytest.mark.asyncio
async def test_a_failed_switch_back_says_kill_and_the_breaker_are_down(monkeypatch):
    """The round-21 review's critic: when the switch back fails, the engine
    is torn down, so KILL answers 503, the daily-loss breaker and the
    reconciler do not run, and an open position keeps only its stop and
    target orders at the broker. The alert and the 502 said only that
    nothing is trading (read as a calm pause); they now say so."""
    from app.api import settings as settings_mod

    calls: list = []

    async def _soft_restart(request):
        calls.append(1)
        return {"ok": False, "rebuilt": False, "reason": "broker unreachable"}

    monkeypatch.setattr(settings_mod, "soft_restart", _soft_restart)
    monkeypatch.setattr(settings_mod, "resolve_trading_credentials",
                        lambda s, m: SimpleNamespace(present=True))
    audit = _Audit()
    state = SimpleNamespace(
        settings=SimpleNamespace(mode="LIVE"), engine_state_repo=_ES(),
        audit_logger=audit, alpaca=_Alp(_acct()), live_lock=None,
    )
    with pytest.raises(HTTPException) as ei:
        await mode_mod._switch_mode(_req(state), "PAPER")
    detail = str(ei.value.detail)
    note = next(p for a, p in audit.rows if a == "MODE_SWITCH_REVERT_FAILED")["note"]
    for text in (detail, note):
        assert "nothing is trading" in text
        assert "KILL" in text and "daily-loss breaker" in text
        assert "stop and target orders" in text
        assert "relaunch the app now" in text.lower()


def test_the_installed_app_trusts_no_dev_server_origin_by_default(monkeypatch):
    """split security#3 — the frozen build shipped the Vite dev origins
    (localhost:5173) as trusted; on this machine that port is another app.
    The installed app now defaults CORS_ORIGINS to none; an explicit value
    is kept, and a source run keeps the dev default."""
    import cli
    from app.config import Settings

    # P.103 round 23 (security#2) — record the variable's original state
    # BEFORE the function writes it directly (os.environ.setdefault is not
    # seen by monkeypatch): a plain delenv of an absent key records nothing,
    # and the later setenv then recorded "[]" as the value to restore, so
    # CORS_ORIGINS="[]" leaked into every later test in the process.
    monkeypatch.setenv("CORS_ORIGINS", "placeholder")
    monkeypatch.delenv("CORS_ORIGINS")
    monkeypatch.setattr(cli, "IS_FROZEN", True)
    cli._frozen_security_defaults()
    assert Settings().cors_origins == []

    monkeypatch.setenv("CORS_ORIGINS", '["http://localhost:5555"]')
    cli._frozen_security_defaults()
    assert Settings().cors_origins == ["http://localhost:5555"]

    monkeypatch.delenv("CORS_ORIGINS", raising=False)
    monkeypatch.setattr(cli, "IS_FROZEN", False)
    cli._frozen_security_defaults()
    assert "CORS_ORIGINS" not in __import__("os").environ
    assert "http://localhost:5173" in Settings().cors_origins


def test_the_cli_applies_the_frozen_defaults_before_the_app_starts():
    import inspect

    import cli

    src = inspect.getsource(cli.main)
    assert "_frozen_security_defaults()" in src
    assert src.index("_frozen_security_defaults()") < src.index("app.main:create_app")
