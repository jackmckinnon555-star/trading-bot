"""P.91 Batch 3 — LIVE broker-read stall is CRITICAL, once per episode.

`_refresh_account_cache` failing continuously in LIVE for > LIVE_BROKER_STALL_S
audits LIVE_BROKER_READ_STALLED exactly once; the first success afterwards
audits LIVE_BROKER_READ_RECOVERED and re-arms the detector. PAPER/DEMO never
emit either (they keep the P.77.0 last-known-equity fallback instead).
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.modules.strategies import orchestrator as orch_mod
from app.modules.strategies.orchestrator import StrategyOrchestrator


class _Broker:
    def __init__(self):
        self.fail = True

    async def get_account(self):
        if self.fail:
            raise RuntimeError("dns down")
        return SimpleNamespace(equity=20_000.0)


class _Audit:
    def __init__(self):
        self.rows: list[tuple[str, dict]] = []

    async def record(self, *, action, user, payload):
        self.rows.append((action, payload))


def _orch(mode: str, broker: _Broker, audit: _Audit) -> StrategyOrchestrator:
    return StrategyOrchestrator(
        market_data=None, sizer=None,
        executor=SimpleNamespace(alpaca=broker, mode=mode),
        kill_switch=None, audit_logger=audit,
    )


@pytest.mark.asyncio
async def test_live_stall_audits_once_then_recovery(monkeypatch):
    broker, audit = _Broker(), _Audit()
    o = _orch("LIVE", broker, audit)
    clock = {"t": 1000.0}
    monkeypatch.setattr(orch_mod.time, "monotonic", lambda: clock["t"])

    await o._refresh_account_cache()            # first failure → episode starts
    assert o._acct_fail_since == 1000.0 and audit.rows == []
    clock["t"] += orch_mod.LIVE_BROKER_STALL_S - 1
    await o._refresh_account_cache()            # under the threshold → silent
    assert audit.rows == []
    clock["t"] += 2
    await o._refresh_account_cache()            # > 10 min → CRITICAL, once
    await o._refresh_account_cache()
    await o._refresh_account_cache()
    assert [a for a, _ in audit.rows] == ["LIVE_BROKER_READ_STALLED"]
    assert audit.rows[0][1]["stalled_for_s"] >= orch_mod.LIVE_BROKER_STALL_S

    broker.fail = False
    await o._refresh_account_cache()            # recovery
    assert [a for a, _ in audit.rows] == [
        "LIVE_BROKER_READ_STALLED", "LIVE_BROKER_READ_RECOVERED",
    ]
    assert o._cached_equity == 20_000.0
    assert o._acct_fail_since is None and o._acct_stalled_audited is False

    # a NEW episode re-arms from scratch
    broker.fail = True
    await o._refresh_account_cache()
    clock["t"] += orch_mod.LIVE_BROKER_STALL_S + 5
    await o._refresh_account_cache()
    assert [a for a, _ in audit.rows].count("LIVE_BROKER_READ_STALLED") == 2


@pytest.mark.asyncio
async def test_brief_blip_then_recovery_emits_nothing(monkeypatch):
    broker, audit = _Broker(), _Audit()
    o = _orch("LIVE", broker, audit)
    clock = {"t": 0.0}
    monkeypatch.setattr(orch_mod.time, "monotonic", lambda: clock["t"])
    await o._refresh_account_cache()
    clock["t"] += 30
    broker.fail = False
    await o._refresh_account_cache()
    assert audit.rows == []                     # a 30 s blip is not an episode
    assert o._acct_fail_since is None


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["PAPER", "DEMO"])
async def test_paper_and_demo_never_emit_stall_audits(monkeypatch, mode):
    broker, audit = _Broker(), _Audit()
    o = _orch(mode, broker, audit)
    clock = {"t": 0.0}
    monkeypatch.setattr(orch_mod.time, "monotonic", lambda: clock["t"])
    for _ in range(3):
        await o._refresh_account_cache()
        clock["t"] += orch_mod.LIVE_BROKER_STALL_S
    assert audit.rows == []
    assert o._acct_fail_since is None


def test_new_actions_are_critical_for_the_health_badge():
    from app.api.health import is_critical_audit_action

    for a in (
        "LIVE_ACCOUNT_BLOCKED", "LIVE_BROKER_READ_STALLED", "LIVE_VENUE_MISMATCH",
        "PAPER_VENUE_MISMATCH", "LIVE_PROMOTION_OVERRIDE",
    ):
        assert is_critical_audit_action(a), a
    # the recovery / veto rows are informational, not red
    for a in ("LIVE_BROKER_READ_RECOVERED", "LIVE_SHORT_VETOED", "LIVE_PDT_HEADROOM_BLOCKED",
              "LIVE_LIMITS_CHANGED"):
        assert not is_critical_audit_action(a), a
