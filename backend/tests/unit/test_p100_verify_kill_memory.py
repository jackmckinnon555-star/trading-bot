"""P.100 verification V10 — a LIVE kill held only in memory is not lost.

Scenario (probed): the LIVE KILL runs while the database write fails, so there
is no row and only `live.killed=True`. A switch to PAPER replaced the carried
snapshot with an un-killed PAPER one, and the return to LIVE started
un-killed. Separately, a carried memory kill was never re-written once the
database recovered, so the next relaunch lifted it.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.api.settings import _capture_prior_kill, _restore_kill_state
from app.modules.executor.kill_switch import KillSwitch


class _ES:
    def __init__(self, **d):
        self.d = dict(d)
        self.fail_get = False

    async def get(self, k):
        if self.fail_get:
            raise RuntimeError("database is locked")
        return self.d.get(k)

    async def set(self, k, v):
        self.d[k] = v


class _Orch:
    def __init__(self):
        self.paused = False

    async def pause(self):
        self.paused = True


def _switch(mode, *, killed=False, reason=None, es=None):
    ks = KillSwitch(alpaca=SimpleNamespace(), trades_repo=None, mode=mode,
                    engine_state_repo=es)  # type: ignore[arg-type]
    ks.restore_killed_state(killed)
    ks._kill_reason = reason
    return ks


def test_a_live_kill_survives_a_paper_visit():
    state = SimpleNamespace(kill_switch=_switch("LIVE", killed=True, reason="operator_kill_via_ui"))
    carry, reason = _capture_prior_kill(state, "PAPER")
    assert carry is False  # a LIVE kill is not dragged into PAPER

    state.kill_switch = _switch("PAPER", killed=False)
    carry, reason = _capture_prior_kill(state, "LIVE")
    assert carry is True
    assert reason == "operator_kill_via_ui"


def test_the_live_kill_rides_through_several_non_live_rebuilds():
    state = SimpleNamespace(kill_switch=_switch("LIVE", killed=True, reason="DAILY_LOSS_5PCT"))
    _capture_prior_kill(state, "PAPER")
    state.kill_switch = _switch("PAPER")
    _capture_prior_kill(state, "DEMO")
    state.kill_switch = _switch("DEMO")
    assert _capture_prior_kill(state, "LIVE") == (True, "DAILY_LOSS_5PCT")


def test_a_lifted_live_kill_is_not_resurrected():
    state = SimpleNamespace(kill_switch=_switch("LIVE", killed=True))
    _capture_prior_kill(state, "LIVE")
    state.kill_switch = _switch("LIVE", killed=False)  # Start pressed in LIVE
    _capture_prior_kill(state, "PAPER")
    state.kill_switch = _switch("PAPER")
    assert _capture_prior_kill(state, "LIVE")[0] is False


@pytest.mark.asyncio
async def test_a_memory_kill_is_written_once_the_row_is_readable():
    es = _ES()
    rebuilt = _switch("LIVE", es=es)
    state = SimpleNamespace(settings=SimpleNamespace(mode="LIVE"), engine_state_repo=es)
    await _restore_kill_state(state, rebuilt, _Orch(), prior_killed=True,
                              prior_reason="operator_kill_via_ui")
    assert rebuilt.killed is True
    row = es.d["kill_paused"]
    assert row["killed"] is True and row["mode"] == "LIVE"
    assert row["reason"] == "operator_kill_via_ui"


@pytest.mark.asyncio
async def test_an_existing_killed_row_is_left_alone():
    existing = {"killed": True, "mode": "LIVE", "reason": "DAILY_LOSS_5PCT", "ts": "x"}
    es = _ES(kill_paused=dict(existing))
    rebuilt = _switch("LIVE", es=es)
    state = SimpleNamespace(settings=SimpleNamespace(mode="LIVE"), engine_state_repo=es)
    await _restore_kill_state(state, rebuilt, _Orch(), prior_killed=True)
    assert es.d["kill_paused"] == existing


@pytest.mark.asyncio
async def test_an_unreadable_row_is_not_overwritten():
    es = _ES()
    es.fail_get = True
    rebuilt = _switch("LIVE", es=es)
    state = SimpleNamespace(settings=SimpleNamespace(mode="LIVE"), engine_state_repo=es)
    await _restore_kill_state(state, rebuilt, _Orch(), prior_killed=True)
    assert rebuilt.killed is True
    assert "kill_paused" not in es.d
