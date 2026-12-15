"""P.92 Part B — the critical-audit fan-out chain.

The ONE guarantee: the ledger ingest is best-effort and the alert fan-out
ALWAYS runs — an ingest bug can never mute an alert. Tested against the
real builder (`make_critical_audit_fanout`), not a copy of its logic.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.modules.ops.incident_ingest import make_critical_audit_fanout

# A real member of health._CRITICAL_EXACT + one that never will be.
CRITICAL = "TRADE_CLOSE_FAILED"
BENIGN = "STRATEGY_TRADE_SUBMITTED"
RECOVERY = "LIVE_BROKER_READ_RECOVERED"


class _Repo:
    def __init__(self):
        self.upserts: list = []
        self.resolves: list = []

    async def upsert_occurrence(self, *, action, payload):
        self.upserts.append((action, payload))
        return f"{action}:fp"

    async def open_count(self):
        return len(self.upserts)

    async def auto_resolve(self, *, recovery_action):
        self.resolves.append(recovery_action)
        return True


class _RaisingRepo(_Repo):
    async def upsert_occurrence(self, *, action, payload):
        raise RuntimeError("ledger db down")

    async def auto_resolve(self, *, recovery_action):
        raise RuntimeError("ledger db down")


class _Sink:
    def __init__(self):
        self.calls: list = []

    async def critical_action(self, action, payload):
        self.calls.append((action, payload))


def _hook(repo, sink):
    state = SimpleNamespace(open_incidents=None)
    return (
        make_critical_audit_fanout(
            state=state, incident_repo=repo, alert_sink=sink
        ),
        state,
    )


@pytest.mark.asyncio
async def test_critical_action_ingests_then_alerts():
    repo, sink = _Repo(), _Sink()
    hook, state = _hook(repo, sink)
    await hook(CRITICAL, {"symbol": "AAPL"})
    assert repo.upserts == [(CRITICAL, {"symbol": "AAPL"})]
    assert sink.calls == [(CRITICAL, {"symbol": "AAPL"})]
    assert state.open_incidents == 1  # health-badge cache refreshed


@pytest.mark.asyncio
async def test_benign_action_touches_neither():
    repo, sink = _Repo(), _Sink()
    hook, _ = _hook(repo, sink)
    await hook(BENIGN, {})
    assert repo.upserts == []
    assert sink.calls == []


@pytest.mark.asyncio
async def test_recovery_action_auto_resolves_without_alerting():
    repo, sink = _Repo(), _Sink()
    hook, _ = _hook(repo, sink)
    await hook(RECOVERY, {})
    assert repo.resolves == [RECOVERY]
    assert sink.calls == []  # a recovery is good news, not an alert


@pytest.mark.asyncio
async def test_a_broken_ledger_never_mutes_the_alert():
    """THE guarantee. The durable audit write already happened before the
    hook fires; a ledger failure inside the hook must cost nothing but a
    warning line — the operator's alert still goes out."""
    repo, sink = _RaisingRepo(), _Sink()
    hook, _ = _hook(repo, sink)
    await hook(CRITICAL, {"symbol": "AAPL"})  # must not raise
    assert sink.calls == [(CRITICAL, {"symbol": "AAPL"})]


@pytest.mark.asyncio
async def test_a_broken_ledger_never_breaks_a_recovery_pass():
    repo, sink = _RaisingRepo(), _Sink()
    hook, _ = _hook(repo, sink)
    await hook(RECOVERY, {})  # must not raise
    assert sink.calls == []
