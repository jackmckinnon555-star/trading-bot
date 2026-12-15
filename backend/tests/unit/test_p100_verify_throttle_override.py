"""P.100 verification V14/V23 — the operator's drawdown override must hold in LIVE.

`throttle_state_for_mode` ignores an unstamped record in LIVE (review S02).
The recovery-confirm endpoint wrote its cleared_state WITHOUT a mode stamp,
so on the throttle's very next LIVE run the cooldown vanished and the tier —
the kill tier included — re-engaged, undoing the operator's override.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.api.learning import DrawdownRecoveryConfirmIn, drawdown_recovery_confirm
from app.modules.risk.drawdown_throttle import DEFAULT_LEVELS, DrawdownThrottle
from tests.unit.test_drawdown_throttle import (
    _FakeAudit,
    _FakeEquityRepo,
    _FakeKillSwitch,
    _FakeStateRepo,
    _row,
)


def _live_throttle(state: _FakeStateRepo, ks: _FakeKillSwitch) -> DrawdownThrottle:
    return DrawdownThrottle(
        equity_repo=_FakeEquityRepo([_row(100), _row(89)]),  # 11% -> kill tier
        engine_state_repo=state,
        orchestrator=SimpleNamespace(slots={}),
        audit_logger=_FakeAudit(),
        kill_switch=ks,
        starting_equity=0.0,
        min_history_rows=2,
        min_peak_fraction=0.0,
        levels=DEFAULT_LEVELS,
        mode="LIVE",
    )


def _request(state, throttle) -> SimpleNamespace:
    return SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                engine_state_repo=state,
                audit_logger=_FakeAudit(),
                drawdown_throttle=throttle,
                settings=SimpleNamespace(mode="LIVE"),
            )
        )
    )


@pytest.mark.asyncio
async def test_a_live_override_holds_on_the_next_run():
    state = _FakeStateRepo()
    ks = _FakeKillSwitch()
    t = _live_throttle(state, ks)

    first = await t.run_once()
    assert first.kind == "ENGAGE_LEVEL_N"
    assert len(ks.engaged) == 1

    out = await drawdown_recovery_confirm(
        DrawdownRecoveryConfirmIn(by="operator"), _request(state, t)
    )
    assert out["ok"] is True and out["from_level"] == "DRAWDOWN_KILL"
    assert state.store["drawdown_throttle_state"]["mode"] == "LIVE"

    second = await t.run_once()
    assert second.kind == "STAY"
    assert any("post_override_cooldown" in r for r in second.reasons)
    assert len(ks.engaged) == 1, "the override was undone by a second kill"


@pytest.mark.asyncio
async def test_a_live_operator_cannot_override_another_modes_record():
    state = _FakeStateRepo(
        {"drawdown_throttle_state": {"active_level": "DRAWDOWN_KILL", "mode": "PAPER"}}
    )
    t = _live_throttle(state, _FakeKillSwitch())
    out = await drawdown_recovery_confirm(
        DrawdownRecoveryConfirmIn(by="operator"), _request(state, t)
    )
    assert out == {"ok": True, "no_active_throttle": True}
    assert state.store["drawdown_throttle_state"]["mode"] == "PAPER"
