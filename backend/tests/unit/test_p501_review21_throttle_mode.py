"""P.103 — the drawdown throttle during a rebuild (S1) and a failed
switch-back (M1).

S1 (sleeves#0) — soft_restart re-points the throttle's sleeves at the NEW
engine, then awaits several steps before it swaps `state.orchestrator`. A
throttle RECOVERY landing in that window wrote the OLD engine (through the
setter, which follows `state.orchestrator`), saved the tier as recovered,
and audited sleeves the running engine never got: after the swap the live
strategy stayed at the tier's cut with no tier active, until a relaunch.
The throttle now skips (SKIPPED_REBUILD, nothing persisted) while a
soft_restart or a mode switch is in progress, and the loop re-checks soon;
a probe that raises is ignored (it evaluates as before).

M1 — when a mode switch failed and its switch BACK failed too, the engine was
dead until a relaunch and only a log line said so. It now writes a CRITICAL
MODE_SWITCH_REVERT_FAILED audit row (red badge, incident, alert), and the
502 says nothing is trading until the app is relaunched.

Each test fails on the pre-P.103 code unless labelled control.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api import mode as mode_mod
from app.modules.risk.drawdown_throttle import DEFAULT_LEVELS, DrawdownThrottle
from tests.unit.test_drawdown_throttle import (
    _FakeAudit,
    _FakeEquityRepo,
    _FakeStateRepo,
    _row,
)
from tests.unit.test_mode_switch_contract import (
    _ES,
    _Alp,
    _Audit,
    _acct,
    _req,
    _wire_settings_module,
)


def _engine(sleeve=0.20):
    from app.modules.strategies.orchestrator import StrategySlot

    slot = StrategySlot(strategy=SimpleNamespace(sleeve_pct=sleeve))
    orch = SimpleNamespace(slots={"TOM": slot})

    async def _setter(sid, sl):
        s = orch.slots.get(sid)
        if s is not None:
            s.strategy.sleeve_pct = float(sl)
        return float(sl)

    return orch, slot, _setter


def _throttle(orch, setter, *, rows, state=None, audit=None, **kw):
    return DrawdownThrottle(
        equity_repo=_FakeEquityRepo(rows),
        engine_state_repo=state or _FakeStateRepo(),
        orchestrator=orch,
        audit_logger=audit or _FakeAudit(),
        sleeve_setter=setter,
        starting_equity=0.0,
        min_history_rows=2,
        min_peak_fraction=0.0,
        levels=DEFAULT_LEVELS,
        **kw,
    )


# ─────────────────────────── S1 ───────────────────────────


@pytest.mark.asyncio
async def test_a_drawdown_during_a_rebuild_is_skipped_and_nothing_is_persisted():
    orch, slot, setter = _engine()
    state, audit = _FakeStateRepo(), _FakeAudit()
    t = _throttle(orch, setter, rows=[_row(100), _row(95)], state=state, audit=audit,
                  rebuild_in_progress=lambda: True)
    decision = await t.run_once()
    assert decision.kind == "SKIPPED_REBUILD"
    assert slot.strategy.sleeve_pct == pytest.approx(0.20)
    assert state.store == {}
    assert audit.records == []


@pytest.mark.asyncio
async def test_a_recovery_during_a_rebuild_leaves_the_tier_active():
    """The finding's case: tier 50PCT active over TOM's 0.08, TOM at 0.04,
    and the equity has recovered. During the rebuild the recovery is not
    written (the tier stays active, TOM stays at 0.04); once the rebuild is
    over the next run recovers it on the engine the throttle points at."""
    orch, slot, setter = _engine(0.04)
    prior = {
        "active_level": "DRAWDOWN_THROTTLE_50PCT",
        "pre_throttle_sleeves": {"TOM": 0.08},
        "consecutive_recovery_evals": 0,
        "peak_combined_pnl": 100.0,
        "mode": "PAPER",
    }
    state = _FakeStateRepo({"drawdown_throttle_state": dict(prior)})
    rebuilding = {"on": True}
    t = _throttle(orch, setter, rows=[_row(100), _row(100)], state=state,
                  rebuild_in_progress=lambda: rebuilding["on"],
                  recovery_evals_required=1)
    first = await t.run_once()
    assert first.kind == "SKIPPED_REBUILD"
    assert state.store["drawdown_throttle_state"] == prior
    assert slot.strategy.sleeve_pct == pytest.approx(0.04)
    rebuilding["on"] = False
    second = await t.run_once()
    assert second.kind == "RECOVERY"
    assert slot.strategy.sleeve_pct == pytest.approx(0.08)


@pytest.mark.asyncio
async def test_control_a_probe_that_raises_is_ignored():
    """control — the throttle evaluates as before when the probe fails."""
    orch, slot, setter = _engine()

    def _boom():
        raise RuntimeError("state unreadable")

    t = _throttle(orch, setter, rows=[_row(100), _row(95)], rebuild_in_progress=_boom)
    decision = await t.run_once()
    assert decision.kind == "ENGAGE_LEVEL_N"
    assert slot.strategy.sleeve_pct == pytest.approx(0.10)


def test_the_heartbeat_error_text_after_a_long_run_of_skips():
    # P.103 round 22 — renamed: this checks the helper's text only. The loop
    # and the heartbeat are tested in test_p501_review22_throttle_loop.py.
    from app.modules.risk.drawdown_throttle import rebuild_skip_error

    assert rebuild_skip_error(None, now=1000.0) is None
    assert rebuild_skip_error(100.0, now=100.0 + 899) is None
    msg = rebuild_skip_error(100.0, now=100.0 + 901)
    assert msg is not None and "rebuild" in msg and "901" in msg


@pytest.mark.asyncio
async def test_the_skip_start_is_kept_until_a_run_evaluates():
    orch, _slot, setter = _engine()
    flag = {"on": True}
    t = _throttle(orch, setter, rows=[_row(100), _row(100)],
                  rebuild_in_progress=lambda: flag["on"])
    await t.run_once()
    first = t.rebuild_skipped_since
    assert first is not None
    await t.run_once()
    assert t.rebuild_skipped_since == first
    flag["on"] = False
    await t.run_once()
    assert t.rebuild_skipped_since is None


@pytest.mark.asyncio
async def test_a_mode_switch_is_marked_in_progress_until_it_ends(monkeypatch):
    seen: list = []
    from app.api import settings as settings_mod

    async def _soft_restart(request):
        seen.append(getattr(request.app.state, "mode_switch_in_progress", None))
        return {"ok": True, "rebuilt": True}

    monkeypatch.setattr(settings_mod, "soft_restart", _soft_restart)
    monkeypatch.setattr(settings_mod, "resolve_trading_credentials",
                        lambda s, m: SimpleNamespace(present=True))
    state = SimpleNamespace(
        settings=SimpleNamespace(mode="PAPER"), engine_state_repo=_ES(),
        audit_logger=_Audit(), alpaca=_Alp(_acct()), live_lock=None,
    )
    await mode_mod._switch_mode(_req(state), "DEMO")
    assert seen and all(seen)
    assert not state.mode_switch_in_progress


@pytest.mark.asyncio
async def test_a_failed_switch_clears_the_in_progress_mark(monkeypatch):
    _wire_settings_module(
        monkeypatch,
        rebuild_results=[{"ok": False, "rebuilt": False, "reason": "boom"},
                         {"ok": True, "rebuilt": True}],
    )
    state = SimpleNamespace(
        settings=SimpleNamespace(mode="PAPER"), engine_state_repo=_ES(),
        audit_logger=_Audit(), alpaca=_Alp(_acct()), live_lock=None,
    )
    with pytest.raises(HTTPException):
        await mode_mod._switch_mode(_req(state), "LIVE")
    assert not state.mode_switch_in_progress


# ─────────────────────────── M1 ───────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("revert", ["not_rebuilt", "raises"])
async def test_a_failed_switch_back_is_critical_and_says_nothing_trades(monkeypatch, revert):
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
    with pytest.raises(HTTPException) as ei:
        await mode_mod._switch_mode(_req(state), "LIVE")
    assert ei.value.status_code == 502
    detail = str(ei.value.detail)
    assert "relaunch" in detail.lower() and "nothing is trading" in detail.lower()
    acts = [a for a, _ in audit.rows]
    assert "MODE_SWITCH_REVERT_FAILED" in acts
    payload = next(p for a, p in audit.rows if a == "MODE_SWITCH_REVERT_FAILED")
    assert payload["old_mode"] == "PAPER" and payload["attempted_mode"] == "LIVE"
    from app.api.health import is_critical_audit_action

    assert is_critical_audit_action("MODE_SWITCH_REVERT_FAILED")


@pytest.mark.asyncio
async def test_control_a_switch_back_that_works_is_not_critical(monkeypatch):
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
    with pytest.raises(HTTPException) as ei:
        await mode_mod._switch_mode(_req(state), "LIVE")
    assert "MODE_SWITCH_REVERT_FAILED" not in [a for a, _ in audit.rows]
    assert "relaunch" not in str(ei.value.detail).lower()
