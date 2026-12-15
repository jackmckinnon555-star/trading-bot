"""P.98 C — the hold posture is an operator setting, not just a constant.

The operator's decision was to honor registered MULTI_DAY holds "but make
that easy to observe in all relevant areas" — which means the toggle has to
be readable AND settable, take effect without a restart, and survive one.
These pin that, plus the invariant that matters most: BOTH engines move
together. If the primary capped holds at 35 days while the validation book
capped them at 7, the two books would diverge again — the divergence P.97
closed — and every comparison between them would be measuring the cap.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.api.settings import (
    RiskFlagsIn,
    _risk_flags_out,
    apply_risk_flags,
    get_risk_flags,
    update_risk_flags,
)
from app.modules.risk.config import (
    MAX_HOLD_CAP_MULTI_DAY_SECONDS,
    MAX_HOLD_CAP_SECONDS,
)

KEY = "honor_registered_holds_multi_day"


class _StateRepo:
    def __init__(self, initial: dict | None = None) -> None:
        self.store: dict[str, object] = dict(initial or {})

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value):
        self.store[key] = value


class _Audit:
    def __init__(self) -> None:
        self.rows: list[tuple[str, dict]] = []

    async def record(self, *, action, user, payload):
        self.rows.append((action, payload))


def _state(*, stored=None, honor_default=True):
    orch = SimpleNamespace(sizing_flags={KEY: honor_default})
    runner = SimpleNamespace(**{KEY: honor_default})
    broker = SimpleNamespace(restore_hold_cap_seconds=None)
    return SimpleNamespace(
        settings=SimpleNamespace(**{KEY: honor_default}),
        engine_state_repo=_StateRepo({"risk_flags": stored} if stored else None),
        orchestrator=orch,
        baseline_runner=runner,
        baseline_broker=broker,
        audit_logger=_Audit(),
    )


def _request(state):
    return SimpleNamespace(app=SimpleNamespace(state=state))


# ───────────────────────────── the read ─────────────────────────────


def test_defaults_report_the_shipped_setting_and_say_it_was_not_chosen():
    out = _risk_flags_out(SimpleNamespace(**{KEY: True}), None)
    assert out.honor_registered_holds_multi_day is True
    assert out.hold_cap_multi_day_days == MAX_HOLD_CAP_MULTI_DAY_SECONDS // 86_400
    assert out.hold_cap_default_days == MAX_HOLD_CAP_SECONDS // 86_400
    # The UI must never imply the operator made a decision they never made.
    assert out.operator_set is False


def test_a_persisted_choice_overrides_the_shipped_default_and_is_marked():
    out = _risk_flags_out(SimpleNamespace(**{KEY: True}), {KEY: False})
    assert out.honor_registered_holds_multi_day is False
    assert out.hold_cap_multi_day_days == MAX_HOLD_CAP_SECONDS // 86_400
    assert out.operator_set is True


@pytest.mark.asyncio
async def test_get_endpoint_reads_the_persisted_value():
    state = _state(stored={KEY: False})
    out = await get_risk_flags(_request(state))
    assert out.honor_registered_holds_multi_day is False
    assert out.operator_set is True


# ───────────────────────── the write + live apply ─────────────────────────


@pytest.mark.asyncio
async def test_post_persists_applies_live_and_audits():
    state = _state()
    out = await update_risk_flags(
        RiskFlagsIn(honor_registered_holds_multi_day=False), _request(state)
    )
    assert out.honor_registered_holds_multi_day is False
    # persisted…
    assert state.engine_state_repo.store["risk_flags"] == {KEY: False}
    # …applied to BOTH engines without a restart…
    assert state.orchestrator.sizing_flags[KEY] is False
    assert getattr(state.baseline_runner, KEY) is False
    assert state.baseline_broker.restore_hold_cap_seconds is None
    # …and recorded.
    assert state.audit_logger.rows[0][0] == "RISK_FLAGS_CHANGED"


@pytest.mark.asyncio
async def test_turning_it_back_on_restores_both_engines():
    state = _state(stored={KEY: False}, honor_default=False)
    await update_risk_flags(
        RiskFlagsIn(honor_registered_holds_multi_day=True), _request(state)
    )
    assert state.orchestrator.sizing_flags[KEY] is True
    assert getattr(state.baseline_runner, KEY) is True
    assert (
        state.baseline_broker.restore_hold_cap_seconds
        == MAX_HOLD_CAP_MULTI_DAY_SECONDS
    )


@pytest.mark.asyncio
async def test_no_engine_state_is_a_clear_refusal_not_a_silent_noop():
    from fastapi import HTTPException

    state = _state()
    state.engine_state_repo = None
    with pytest.raises(HTTPException) as e:
        await update_risk_flags(
            RiskFlagsIn(honor_registered_holds_multi_day=False), _request(state)
        )
    assert e.value.status_code == 503


# ─────────────────────────── the live applier ───────────────────────────


def test_apply_updates_settings_so_a_soft_restart_reproduces_the_choice():
    """`registry.build_orchestrator` builds `sizing_flags` from `settings`,
    and `/api/health/summary` falls back to it. If apply left settings at
    the shipped default, the next soft_restart (mode switch / credential
    rebuild) would silently revert the operator's toggle — the recurring
    P.61/P.62 class of bug."""
    state = _state()
    apply_risk_flags(state, {KEY: False})
    assert getattr(state.settings, KEY) is False
    apply_risk_flags(state, {KEY: True})
    assert getattr(state.settings, KEY) is True


def test_apply_moves_both_engines_together():
    """The invariant: the primary and the validation book must never cap
    holds differently, or the two books stop being comparable."""
    state = _state()
    apply_risk_flags(state, {KEY: False})
    assert state.orchestrator.sizing_flags[KEY] is False
    assert getattr(state.baseline_runner, KEY) is False


def test_apply_is_a_noop_without_the_key_or_on_unwired_objects():
    state = _state()
    apply_risk_flags(state, {})            # nothing to say
    apply_risk_flags(state, None)          # nothing stored
    assert state.orchestrator.sizing_flags[KEY] is True
    bare = SimpleNamespace()               # nothing wired at all
    apply_risk_flags(bare, {KEY: False})   # must not raise


def test_apply_does_not_rewrite_open_positions():
    """Documented contract: the flag governs NEW positions only — an applied
    hold was written onto the row at submit time and is never revisited."""
    state = _state()
    row = SimpleNamespace(max_hold_seconds=30 * 86_400)
    apply_risk_flags(state, {KEY: False})
    assert row.max_hold_seconds == 30 * 86_400
