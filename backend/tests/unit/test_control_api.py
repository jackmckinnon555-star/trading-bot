"""P.72 lock-in — /api/control kill/pause/resume/start handler coverage.

These endpoints are the operator's emergency surface (KILL button, pause,
Clear & Resume) and had ZERO direct tests before P.72. Handler-direct
harness (the test_thoughts_endpoint.py pattern): a SimpleNamespace request
whose app.state carries fakes, HTTPException asserted via pytest.raises.

Includes the P.72 regression pin for the /start un-kill bug: the old code
did `ks.killed = False`, but `KillSwitch.killed` is a read-only property,
so the poke ALWAYS raised (swallowed) and /start reported killed:false
while the switch stayed engaged. /start must call `ks.reset()` and report
the honest killed state.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api.control import kill, pause, resume, start
from app.modules.executor.kill_switch import KillSwitch


def _request(**state_attrs) -> SimpleNamespace:
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(**state_attrs)))


class FakeOrchestrator:
    def __init__(self, *, running: bool = True):
        self.running = running
        self.calls: list[str] = []

    async def pause(self):
        self.calls.append("pause")

    async def resume(self):
        self.calls.append("resume")

    async def start(self):
        self.calls.append("start")
        self.running = True


class FakeKillSwitch:
    """Duck-typed switch: property-backed `killed` like the real class."""

    def __init__(self, *, killed: bool = False, engage_raises: bool = False,
                 reset_raises: bool = False):
        self._killed = killed
        self._engage_raises = engage_raises
        self._reset_raises = reset_raises
        self.engage_reasons: list[str] = []

    @property
    def killed(self) -> bool:
        return self._killed

    async def engage(self, *, reason: str = "MANUAL"):
        if self._engage_raises:
            raise RuntimeError("broker down")
        self.engage_reasons.append(reason)
        self._killed = True
        return {"orders_canceled": 0, "positions_closed": 0, "retries": 0}

    async def reset(self) -> None:
        if self._reset_raises:
            raise RuntimeError("persist failed")
        self._killed = False


class FakeAudit:
    def __init__(self, *, raises: bool = False):
        self.rows: list[tuple[str, str, dict]] = []
        self._raises = raises

    async def record(self, *, action: str, user: str, payload: dict):
        if self._raises:
            raise RuntimeError("audit disk full")
        self.rows.append((action, user, payload))

    def actions(self) -> list[str]:
        return [a for a, _, _ in self.rows]


class _StubBrokerForRealKS:
    """Minimal broker surface KillSwitch.engage touches."""

    async def cancel_all_orders(self):
        return 0

    async def close_all_positions(self, cancel_orders: bool = True):
        return []

    async def list_positions(self):
        return []


class _MemEngineState:
    def __init__(self):
        self.values: dict[str, dict] = {}

    async def set(self, key: str, value: dict):
        self.values[key] = value


# ─────────────────────────── /kill ───────────────────────────


@pytest.mark.asyncio
async def test_kill_503_when_kill_switch_not_wired():
    req = _request(kill_switch=None, orchestrator=FakeOrchestrator())
    with pytest.raises(HTTPException) as exc:
        await kill(req)
    assert exc.value.status_code == 503


@pytest.mark.asyncio
async def test_kill_engages_pauses_and_audits():
    ks = FakeKillSwitch()
    orch = FakeOrchestrator()
    audit = FakeAudit()
    req = _request(kill_switch=ks, orchestrator=orch, audit_logger=audit)
    body = await kill(req)
    # P.91 Batch 5 — the response reports what the flatten actually did (an
    # "engaged" that closed nothing while own rows were open is not a
    # completed kill), so the shape is deliberately wider than the old
    # status/killed/paused triple.
    # P.91 Batch 7 — `unverified` carries how many closes the switch could
    # not CONFIRM at the broker; it is what `complete` is derived from now
    # (counting SUBMITTED closes let a partial flatten read as complete).
    # This legacy double returns no `unverified`, so the endpoint falls back
    # to the Batch-5 heuristic and reports None.
    assert body == {
        "status": "killed",
        "killed": True,
        "paused": True,
        "orders_canceled": 0,
        "positions_closed": 0,
        "unverified": None,
        "complete": True,
        # P.100 review (deliberate update) — a press that landed while a
        # flatten was still running, and a re-press re-attempting an
        # incomplete one, are now told apart from a fresh kill.
        "in_progress": False,
        "retry": False,
        "note": None,
    }
    assert ks.killed is True
    assert ks.engage_reasons == ["operator_kill_via_ui"]
    assert orch.calls == ["pause"]
    assert audit.actions() == ["KILL_SWITCH_ENGAGED_API"]


@pytest.mark.asyncio
async def test_kill_engage_failure_maps_to_500():
    req = _request(
        kill_switch=FakeKillSwitch(engage_raises=True),
        orchestrator=FakeOrchestrator(),
    )
    with pytest.raises(HTTPException) as exc:
        await kill(req)
    assert exc.value.status_code == 500


@pytest.mark.asyncio
async def test_kill_works_without_orchestrator_or_audit():
    # Kill must never be blocked by missing auxiliary wiring.
    ks = FakeKillSwitch()
    req = _request(kill_switch=ks, orchestrator=None, audit_logger=None)
    body = await kill(req)
    assert body["killed"] is True
    assert ks.killed is True


@pytest.mark.asyncio
async def test_kill_audit_failure_is_suppressed():
    ks = FakeKillSwitch()
    req = _request(
        kill_switch=ks,
        orchestrator=FakeOrchestrator(),
        audit_logger=FakeAudit(raises=True),
    )
    body = await kill(req)  # must not raise
    assert body["killed"] is True


# ─────────────────────── /pause + /resume ───────────────────────


@pytest.mark.asyncio
async def test_pause_and_resume_503_when_orchestrator_not_wired():
    for handler in (pause, resume):
        with pytest.raises(HTTPException) as exc:
            await handler(_request(orchestrator=None))
        assert exc.value.status_code == 503


@pytest.mark.asyncio
async def test_pause_then_resume_round_trip():
    orch = FakeOrchestrator()
    req = _request(orchestrator=orch)
    body = await pause(req)
    assert body == {"status": "paused", "paused": True}
    body = await resume(req)
    assert body == {"status": "running", "paused": False}
    assert orch.calls == ["pause", "resume"]


@pytest.mark.asyncio
async def test_pause_is_idempotent_at_the_endpoint():
    orch = FakeOrchestrator()
    req = _request(orchestrator=orch)
    assert (await pause(req))["paused"] is True
    assert (await pause(req))["paused"] is True
    assert orch.calls == ["pause", "pause"]


# ─────────────────────────── /start ───────────────────────────


@pytest.mark.asyncio
async def test_start_503_when_orchestrator_not_wired():
    with pytest.raises(HTTPException) as exc:
        await start(_request(orchestrator=None, kill_switch=FakeKillSwitch()))
    assert exc.value.status_code == 503


@pytest.mark.asyncio
async def test_start_clears_real_engaged_kill_switch_via_reset():
    """P.72 regression — the REAL KillSwitch class, engaged, must come back
    killed=False after /start (the old `ks.killed = False` poke raised
    AttributeError on the read-only property and left it engaged)."""
    engine_state = _MemEngineState()
    ks = KillSwitch(
        alpaca=_StubBrokerForRealKS(),
        engine_state_repo=engine_state,
        broadcaster=None,
    )
    await ks.engage(reason="test")
    assert ks.killed is True
    orch = FakeOrchestrator(running=True)
    audit = FakeAudit()
    body = await start(
        _request(orchestrator=orch, kill_switch=ks, audit_logger=audit)
    )
    assert ks.killed is False
    assert body["killed"] is False
    assert body["status"] == "running"
    # reset() also persists the cleared state (the poke never did).
    assert engine_state.values["kill_paused"]["killed"] is False
    # The clear is audited so LIVE DECISIONS shows it.
    assert "KILL_SWITCH_CLEARED_API" in audit.actions()


@pytest.mark.asyncio
async def test_start_reports_honest_killed_state_when_reset_fails():
    ks = FakeKillSwitch(killed=True, reset_raises=True)
    audit = FakeAudit()
    body = await start(
        _request(
            orchestrator=FakeOrchestrator(),
            kill_switch=ks,
            audit_logger=audit,
        )
    )
    # No longer lies: the switch is still engaged and the response says so.
    assert ks.killed is True
    assert body["killed"] is True
    # And no "cleared" audit row is fabricated.
    assert "KILL_SWITCH_CLEARED_API" not in audit.actions()


@pytest.mark.asyncio
async def test_start_boots_a_stopped_orchestrator():
    orch = FakeOrchestrator(running=False)
    body = await start(_request(orchestrator=orch, kill_switch=None))
    assert orch.calls == ["start", "resume"]
    assert body["started"] is True
    assert body["killed"] is False


@pytest.mark.asyncio
async def test_start_skips_orchestrator_start_when_already_running():
    orch = FakeOrchestrator(running=True)
    await start(_request(orchestrator=orch, kill_switch=None))
    assert orch.calls == ["resume"]


@pytest.mark.asyncio
async def test_start_orchestrator_start_failure_maps_to_500():
    class BoomOrch(FakeOrchestrator):
        async def start(self):
            raise RuntimeError("wiring broken")

    with pytest.raises(HTTPException) as exc:
        await start(
            _request(orchestrator=BoomOrch(running=False), kill_switch=None)
        )
    assert exc.value.status_code == 500
