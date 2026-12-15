"""P.100 review C06 / C07 — the typed promotion override's 7-day expiry.

  * C07 — at boot, an EXPIRED override drops its marker but is not itself a
    blocker: a strategy whose gate now passes is re-armed (the documented
    intent), and one whose gate still refuses is refused with
    `promotion_override_expired` named in the reasons.
  * C06 — the expiry is enforced in the RUNNING process. Before this fix
    only the boot replay read `override_is_valid`, so a backend that stayed
    up kept trading real money on an override the audit row said had lapsed.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.api.health import is_critical_audit_action
from app.modules.strategies.live_enable import (
    LIVE_OVERRIDES_KEY,
    REASON_OVERRIDE_EXPIRED,
    enforce_live_override_expiry,
    is_safety_disable_reason,
    replay_live_overrides,
)
from tests.unit.test_live_boot_replay import (
    _ES,
    _Audit,
    _orch,
    _seed_passing,
    _state,
    _Strat,
)


def _expired_entry(days: float = 8.0) -> dict:
    at = datetime.now(UTC) - timedelta(days=days)
    return {
        "enabled": True,
        "override": True,
        "at": at.isoformat(),
        "expires_at": (at + timedelta(days=7)).isoformat(),
    }


def _fresh_entry() -> dict:
    at = datetime.now(UTC) - timedelta(days=1)
    return {
        "enabled": True,
        "override": True,
        "at": at.isoformat(),
        "expires_at": (at + timedelta(days=7)).isoformat(),
    }


# ───────────────────────── C07 — boot replay ─────────────────────────


@pytest.mark.asyncio
async def test_expired_override_with_a_passing_gate_is_re_armed(db, tmp_path):
    await _seed_passing(db, "A", tmp_path)
    es = _ES(**{LIVE_OVERRIDES_KEY: {"A": _expired_entry()}})
    audit = _Audit()
    st = _state(orch=_orch(_Strat("A")), db=db, es=es, audit=audit, tmp_path=tmp_path)
    out = await replay_live_overrides(st)
    assert out == {"A": "enabled"}
    assert st.orchestrator.slots["A"].enabled is True
    assert "LIVE_ENABLE_REPLAY_REFUSED" not in audit.actions()
    # the gate armed it, not the lapsed override
    assert "LIVE_PROMOTION_OVERRIDE_REPLAYED" not in audit.actions()


@pytest.mark.asyncio
async def test_expired_override_with_a_failing_gate_is_refused_and_named(db, tmp_path):
    es = _ES(**{LIVE_OVERRIDES_KEY: {"A": _expired_entry()}})
    audit = _Audit()
    st = _state(orch=_orch(_Strat("A")), db=db, es=es, audit=audit, tmp_path=tmp_path)
    out = await replay_live_overrides(st)
    assert out == {"A": "refused"}
    assert st.orchestrator.slots["A"].enabled is False
    row = next(p for a, p in audit.rows if a == "LIVE_ENABLE_REPLAY_REFUSED")
    assert REASON_OVERRIDE_EXPIRED in row["reasons"]
    # the gate's own reasons still travel with it
    assert len(row["reasons"]) > 1


# ───────────────────────── C06 — in process ─────────────────────────


@pytest.mark.asyncio
async def test_a_running_process_stands_down_an_expired_override(db, tmp_path):
    es = _ES(**{LIVE_OVERRIDES_KEY: {"A": _expired_entry()}})
    audit = _Audit()
    st = _state(orch=_orch(_Strat("A"), enabled=True), db=db, es=es, audit=audit,
                tmp_path=tmp_path)
    st.live_ramp.start("A")
    out = await enforce_live_override_expiry(st)
    assert out == {"A": "stood_down"}
    assert st.orchestrator.slots["A"].enabled is False
    assert st.orchestrator.slots["A"].disabled_reason == REASON_OVERRIDE_EXPIRED
    row = next(p for a, p in audit.rows if a == "LIVE_PROMOTION_OVERRIDE_EXPIRED")
    assert row["strategy_id"] == "A" and row["reasons"]
    assert is_critical_audit_action("LIVE_PROMOTION_OVERRIDE_EXPIRED")


@pytest.mark.asyncio
async def test_the_arming_record_is_kept_so_a_later_boot_can_re_derive_it(db, tmp_path):
    """The stand-down is bookkeeping for the replay, not a new safety fact:
    a strategy that later earns its promotion must re-arm through the gate."""
    entry = _expired_entry()
    es = _ES(**{LIVE_OVERRIDES_KEY: {"A": dict(entry)}})
    st = _state(orch=_orch(_Strat("A"), enabled=True), db=db, es=es, tmp_path=tmp_path)
    await enforce_live_override_expiry(st)
    assert es.d[LIVE_OVERRIDES_KEY]["A"] == entry
    assert is_safety_disable_reason(REASON_OVERRIDE_EXPIRED) is False


@pytest.mark.asyncio
async def test_a_passing_gate_keeps_an_expired_override_armed(db, tmp_path):
    await _seed_passing(db, "A", tmp_path)
    es = _ES(**{LIVE_OVERRIDES_KEY: {"A": _expired_entry()}})
    audit = _Audit()
    st = _state(orch=_orch(_Strat("A"), enabled=True), db=db, es=es, audit=audit,
                tmp_path=tmp_path)
    out = await enforce_live_override_expiry(st)
    assert out == {"A": "kept_gate_allows"}
    assert st.orchestrator.slots["A"].enabled is True
    assert "LIVE_PROMOTION_OVERRIDE_EXPIRED" not in audit.actions()


@pytest.mark.asyncio
async def test_a_valid_override_and_a_gate_arming_are_left_alone(db, tmp_path):
    es = _ES(**{LIVE_OVERRIDES_KEY: {
        "A": _fresh_entry(),
        "B": {"enabled": True, "override": False},
    }})
    st = _state(orch=_orch(_Strat("A"), _Strat("B"), enabled=True), db=db, es=es,
                tmp_path=tmp_path)
    assert await enforce_live_override_expiry(st) == {}
    assert st.orchestrator.slots["A"].enabled is True
    assert st.orchestrator.slots["B"].enabled is True


@pytest.mark.asyncio
async def test_nothing_happens_outside_live_or_when_not_armed(db, tmp_path):
    es = _ES(**{LIVE_OVERRIDES_KEY: {"A": _expired_entry()}})
    st = _state(orch=_orch(_Strat("A"), enabled=True), db=db, es=es, tmp_path=tmp_path)
    st.settings.mode = "PAPER"
    assert await enforce_live_override_expiry(st) == {}
    assert st.orchestrator.slots["A"].enabled is True
    st.settings.mode = "LIVE"
    st.orchestrator.slots["A"].enabled = False
    assert await enforce_live_override_expiry(st) == {}


@pytest.mark.asyncio
async def test_an_uncomputable_verdict_fails_closed(db, tmp_path, monkeypatch):
    from app.modules.strategies import live_enable

    async def _boom(*a, **k):
        raise RuntimeError("db down")

    monkeypatch.setattr(live_enable, "live_verdict", _boom)
    es = _ES(**{LIVE_OVERRIDES_KEY: {"A": _expired_entry()}})
    audit = _Audit()
    st = _state(orch=_orch(_Strat("A"), enabled=True), db=db, es=es, audit=audit,
                tmp_path=tmp_path)
    out = await enforce_live_override_expiry(st)
    assert out == {"A": "stood_down"}
    assert st.orchestrator.slots["A"].enabled is False
    row = next(p for a, p in audit.rows if a == "LIVE_PROMOTION_OVERRIDE_EXPIRED")
    assert row["reasons"] == ["verdict_error(RuntimeError)"]


def test_lifespan_runs_the_enforcer_periodically():
    import inspect

    from app import lifespan

    src = inspect.getsource(lifespan)
    assert "enforce_live_override_expiry(app.state)" in src
    assert 'name="override_expiry"' in src
    assert "override_expiry_task.cancel()" in src
