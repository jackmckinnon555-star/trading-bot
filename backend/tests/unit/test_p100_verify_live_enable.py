"""P.100 verification — the LIVE arming record.

  * V15 — concurrent writers to `strategy_enabled_overrides_live` no longer
    drop each other's records, and an armed strategy whose record is missing
    is re-checked by the in-process enforcer.
  * V17 — the boot replay resumes a ramp the expiry enforcer paused.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from app.api.health import is_critical_audit_action
from app.modules.strategies.live_enable import (
    LIVE_OVERRIDES_KEY,
    REASON_ARMING_RECORD_MISSING,
    _persist_live_override,
    enforce_live_override_expiry,
    record_live_safety_disable,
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


class _SlowES(_ES):
    """Yields between read and write, so unserialised writers interleave."""

    async def get(self, key):
        v = self.d.get(key)
        await asyncio.sleep(0.01)
        return dict(v) if isinstance(v, dict) else v

    async def set(self, key, value):
        # A slow arming-record write: without the lock, the other writer's
        # read lands before this set, and its own later set drops this record.
        if key == LIVE_OVERRIDES_KEY:
            await asyncio.sleep(0.05)
        self.d[key] = value


# ───────────────────────── V15 ─────────────────────────


@pytest.mark.asyncio
async def test_concurrent_arming_writes_keep_every_record(tmp_path):
    es = _SlowES(**{LIVE_OVERRIDES_KEY: {"B": {"enabled": True, "at": "x"}}})
    st = _state(orch=_orch(_Strat("A"), _Strat("B"), enabled=True), es=es, tmp_path=tmp_path)
    st.settings.mode = "LIVE"
    results = await asyncio.gather(
        _persist_live_override(st, "A", {"enabled": True, "override": True}),
        record_live_safety_disable(st, "B", reason="lifecycle_auto_disable"),
    )
    assert results[0] is True
    rec = es.d[LIVE_OVERRIDES_KEY]
    assert set(rec) == {"A", "B"}
    assert rec["A"]["enabled"] is True
    assert rec["B"]["enabled"] is False


@pytest.mark.asyncio
async def test_an_armed_strategy_with_no_record_is_stood_down_when_the_gate_refuses(
    db, tmp_path
):
    es = _ES(**{LIVE_OVERRIDES_KEY: {}})
    audit = _Audit()
    st = _state(orch=_orch(_Strat("A"), enabled=True), db=db, es=es, audit=audit,
                tmp_path=tmp_path)
    st.live_ramp.start("A")
    out = await enforce_live_override_expiry(st)
    assert out == {"A": "stood_down_unrecorded"}
    assert st.orchestrator.slots["A"].enabled is False
    assert st.orchestrator.slots["A"].disabled_reason == REASON_ARMING_RECORD_MISSING
    assert "LIVE_ARMING_RECORD_MISSING" in audit.actions()
    assert is_critical_audit_action("LIVE_ARMING_RECORD_MISSING")


@pytest.mark.asyncio
async def test_an_armed_strategy_with_no_record_is_kept_and_recorded_when_the_gate_allows(
    db, tmp_path
):
    await _seed_passing(db, "A", tmp_path)
    es = _ES(**{LIVE_OVERRIDES_KEY: {}})
    st = _state(orch=_orch(_Strat("A"), enabled=True), db=db, es=es, tmp_path=tmp_path)
    out = await enforce_live_override_expiry(st)
    assert out == {"A": "kept_record_rewritten"}
    assert st.orchestrator.slots["A"].enabled is True
    assert es.d[LIVE_OVERRIDES_KEY]["A"]["enabled"] is True
    assert es.d[LIVE_OVERRIDES_KEY]["A"]["override"] is False


# ───────────────────────── V17 ─────────────────────────


@pytest.mark.asyncio
async def test_the_replay_resumes_a_ramp_the_enforcer_paused(db, tmp_path):
    await _seed_passing(db, "A", tmp_path)
    at = datetime.now(UTC) - timedelta(days=20)
    es = _ES(**{LIVE_OVERRIDES_KEY: {"A": {
        "enabled": True, "override": True, "at": at.isoformat(),
        "expires_at": (at + timedelta(days=7)).isoformat(),
    }}})
    st = _state(orch=_orch(_Strat("A")), db=db, es=es, tmp_path=tmp_path)
    st.live_ramp.start("A")
    st.live_ramp.pause("A")
    assert st.live_ramp.states["A"].paused_at is not None

    out = await replay_live_overrides(st)
    assert out == {"A": "enabled"}
    assert st.live_ramp.states["A"].paused_at is None
    assert "live_ramp_state" in es.d


@pytest.mark.asyncio
async def test_the_replay_starts_a_missing_ramp(db, tmp_path):
    await _seed_passing(db, "A", tmp_path)
    es = _ES(**{LIVE_OVERRIDES_KEY: {"A": {"enabled": True, "override": False}}})
    st = _state(orch=_orch(_Strat("A")), db=db, es=es, tmp_path=tmp_path)
    assert st.live_ramp.states.get("A") is None
    assert await replay_live_overrides(st) == {"A": "enabled"}
    assert st.live_ramp.states["A"].started_at is not None
