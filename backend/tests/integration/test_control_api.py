"""P.72 audit — /api/control/{kill,pause,resume,start} behavior contract.

The engine-control endpoints are the operator's emergency surface: the KILL
button must actually engage the kill switch, pause the orchestrator, and
leave a persistent audit trail; /start must be able to recover from a killed
state. test_p21_p22_endpoints.py smoke-tests these against a real DEMO
lifespan, but none of the failure branches (missing wiring -> 503, component
raise -> 500, audit_logger absent/raising) had coverage. These tests pin the
exact status codes AND the side effects on the wired components, using
SimpleNamespace fakes attached to ``app.state`` — the same override pattern
the other integration tests use (e.g. test_settings_test_endpoint.py).
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest


# ─────────────────────── fakes ───────────────────────


def make_kill_switch(*, fail: bool = False, killed: bool = False):
    """Kill switch double: records engage() reasons, flips .killed.

    P.72.R — mirrors the REAL KillSwitch surface `/start` relies on:
    `reset()` is the public clearer (`ks.killed = False` is a no-op poke
    on the real class's read-only property — the exact p45.0 bug), so the
    double must expose it too. The real-class contract is separately
    pinned by test_start_clears_real_engaged_kill_switch_via_reset.
    """
    ns = SimpleNamespace(killed=killed, engage_calls=[], reset_calls=0)

    async def engage(reason: str = "") -> None:
        if fail:
            raise RuntimeError("engage boom")
        ns.engage_calls.append(reason)
        ns.killed = True

    async def reset() -> None:
        ns.reset_calls += 1
        ns.killed = False

    ns.engage = engage
    ns.reset = reset
    return ns


def make_orchestrator(*, running: bool = True, start_fail: bool = False):
    """Orchestrator double: records pause/resume/start call order."""
    ns = SimpleNamespace(running=running, paused=False, calls=[])

    async def pause() -> None:
        ns.calls.append("pause")
        ns.paused = True

    async def resume() -> None:
        ns.calls.append("resume")
        ns.paused = False

    async def start() -> None:
        if start_fail:
            raise RuntimeError("start boom")
        ns.calls.append("start")
        ns.running = True

    ns.pause = pause
    ns.resume = resume
    ns.start = start
    return ns


def make_audit_logger(*, fail: bool = False):
    """Audit logger double: records record() kwargs."""
    ns = SimpleNamespace(records=[])

    async def record(**kwargs) -> None:
        if fail:
            raise RuntimeError("audit boom")
        ns.records.append(kwargs)

    ns.record = record
    return ns


# ─────────────────────── /api/control/kill ───────────────────────


@pytest.mark.asyncio
async def test_kill_happy_path_engages_pauses_and_audits(app, client):
    ks = make_kill_switch()
    orch = make_orchestrator()
    audit = make_audit_logger()
    app.state.kill_switch = ks
    app.state.orchestrator = orch
    app.state.audit_logger = audit

    r = await client.post("/api/control/kill")

    assert r.status_code == 200, r.text
    body = r.json()
    # P.91 — the kill response carries what the switch actually DID, not a
    # bare "killed". `complete` is the operator-facing verdict: with this
    # double the switch reports no own rows, so nothing was left unflattened.
    assert body["status"] == "killed"
    assert body["killed"] is True
    assert body["paused"] is True
    assert body["complete"] is True
    assert body["note"] is None
    # Kill switch actually engaged with the operator reason.
    assert ks.engage_calls == ["operator_kill_via_ui"]
    assert ks.killed is True
    # Orchestrator paused so ticks stop emitting against a flat account.
    assert orch.calls == ["pause"]
    assert orch.paused is True
    # P.46.B.3 — persistent audit row for the manual UI kill path.
    assert len(audit.records) == 1
    row = audit.records[0]
    assert row["action"] == "KILL_SWITCH_ENGAGED_API"
    assert row["user"] == "operator"
    assert row["payload"] == {"reason": "operator_kill_via_ui"}


@pytest.mark.asyncio
async def test_kill_without_kill_switch_returns_503(app, client):
    orch = make_orchestrator()
    app.state.kill_switch = None
    app.state.orchestrator = orch

    r = await client.post("/api/control/kill")

    assert r.status_code == 503
    # P.103 round 22 — the 503 now says what to do.
    assert r.json()["detail"].startswith("kill_switch not wired")
    assert "Relaunch the app" in r.json()["detail"]
    # Orchestrator untouched — nothing was paused for a kill that never ran.
    assert orch.calls == []


@pytest.mark.asyncio
async def test_kill_engage_raising_returns_500_without_pausing(app, client):
    ks = make_kill_switch(fail=True)
    orch = make_orchestrator()
    audit = make_audit_logger()
    app.state.kill_switch = ks
    app.state.orchestrator = orch
    app.state.audit_logger = audit

    r = await client.post("/api/control/kill")

    assert r.status_code == 500
    assert "kill_switch.engage failed" in r.json()["detail"]
    assert "engage boom" in r.json()["detail"]
    # Engage raised before any side effect — no pause, no audit row.
    assert orch.calls == []
    assert audit.records == []


@pytest.mark.asyncio
async def test_kill_tolerates_absent_audit_logger(app, client):
    ks = make_kill_switch()
    orch = make_orchestrator()
    app.state.kill_switch = ks
    app.state.orchestrator = orch
    # Truly absent, not just None — getattr(..., None) must cover it.
    if hasattr(app.state, "audit_logger"):
        del app.state.audit_logger

    r = await client.post("/api/control/kill")

    assert r.status_code == 200, r.text
    assert r.json()["killed"] is True
    assert ks.engage_calls == ["operator_kill_via_ui"]
    assert orch.calls == ["pause"]


@pytest.mark.asyncio
async def test_kill_suppresses_audit_record_failure(app, client):
    """A broken audit logger must never turn a successful kill into a 500."""
    ks = make_kill_switch()
    orch = make_orchestrator()
    app.state.kill_switch = ks
    app.state.orchestrator = orch
    app.state.audit_logger = make_audit_logger(fail=True)

    r = await client.post("/api/control/kill")

    assert r.status_code == 200, r.text
    body = r.json()
    # P.91 — the kill response carries what the switch actually DID, not a
    # bare "killed". `complete` is the operator-facing verdict: with this
    # double the switch reports no own rows, so nothing was left unflattened.
    assert body["status"] == "killed"
    assert body["killed"] is True
    assert body["paused"] is True
    assert body["complete"] is True
    assert body["note"] is None
    assert ks.killed is True
    assert orch.calls == ["pause"]


# ─────────────────────── /api/control/pause ───────────────────────


@pytest.mark.asyncio
async def test_pause_happy_and_idempotent_double_pause(app, client):
    orch = make_orchestrator()
    app.state.orchestrator = orch

    r1 = await client.post("/api/control/pause")
    assert r1.status_code == 200
    assert r1.json() == {"status": "paused", "paused": True}
    assert orch.paused is True

    # Pausing an already-paused engine is a no-op success, not an error.
    r2 = await client.post("/api/control/pause")
    assert r2.status_code == 200
    assert r2.json() == {"status": "paused", "paused": True}
    assert orch.calls == ["pause", "pause"]
    assert orch.paused is True


@pytest.mark.asyncio
async def test_pause_without_orchestrator_returns_503(app, client):
    app.state.orchestrator = None

    r = await client.post("/api/control/pause")

    assert r.status_code == 503
    assert r.json()["detail"] == "orchestrator not wired"


# ─────────────────────── /api/control/resume ───────────────────────


@pytest.mark.asyncio
async def test_resume_happy_path(app, client):
    orch = make_orchestrator()
    orch.paused = True
    app.state.orchestrator = orch

    r = await client.post("/api/control/resume")

    assert r.status_code == 200
    assert r.json() == {"status": "running", "paused": False}
    assert orch.calls == ["resume"]
    assert orch.paused is False


@pytest.mark.asyncio
async def test_resume_without_orchestrator_returns_503(app, client):
    app.state.orchestrator = None

    r = await client.post("/api/control/resume")

    assert r.status_code == 503
    assert r.json()["detail"] == "orchestrator not wired"


# ─────────────────────── /api/control/start ───────────────────────


@pytest.mark.asyncio
async def test_start_clears_killed_and_starts_stopped_orchestrator(
    app, client
):
    ks = make_kill_switch(killed=True)
    orch = make_orchestrator(running=False)
    app.state.kill_switch = ks
    app.state.orchestrator = orch

    r = await client.post("/api/control/start")

    assert r.status_code == 200, r.text
    assert r.json() == {
        "status": "running",
        "killed": False,
        "paused": False,
        "started": True,
    }
    # Killed flag cleared, then the stopped engine started, then unpaused.
    assert ks.killed is False
    assert orch.calls == ["start", "resume"]
    assert orch.running is True
    assert orch.paused is False


@pytest.mark.asyncio
async def test_start_skips_start_when_already_running(app, client):
    orch = make_orchestrator(running=True)
    orch.paused = True
    app.state.orchestrator = orch
    app.state.kill_switch = None  # tolerated: un-kill is best-effort only

    r = await client.post("/api/control/start")

    assert r.status_code == 200, r.text
    assert r.json()["started"] is True
    # Already running — only the resume fires, no redundant start().
    assert orch.calls == ["resume"]
    assert orch.paused is False


@pytest.mark.asyncio
async def test_start_without_orchestrator_returns_503(app, client):
    app.state.orchestrator = None
    app.state.kill_switch = make_kill_switch(killed=True)

    r = await client.post("/api/control/start")

    assert r.status_code == 503
    assert r.json()["detail"] == "orchestrator not wired"
    # Orchestrator check comes first — killed flag stays untouched.
    assert app.state.kill_switch.killed is True


@pytest.mark.asyncio
async def test_start_orchestrator_start_raising_returns_500(app, client):
    ks = make_kill_switch(killed=True)
    orch = make_orchestrator(running=False, start_fail=True)
    app.state.kill_switch = ks
    app.state.orchestrator = orch

    r = await client.post("/api/control/start")

    assert r.status_code == 500
    assert "orchestrator.start failed" in r.json()["detail"]
    assert "start boom" in r.json()["detail"]
    # start() raised before resume — the engine must not report unpaused.
    assert "resume" not in orch.calls


# ─────────────────── /api/control/shutdown (P.78.A2) ───────────────────
#
# The in-app "Quit TRA Trading" control. Shares ONE code path with the
# tray's Quit item via app.shutdown; the contract here is: confirm-gated
# (400), honest when this process doesn't own its lifecycle (503, and NO
# audit row — a headless instance must never log a phantom quit), audited
# BEFORE the trigger on the happy path.


@pytest.fixture()
def _clean_shutdown_handler():
    """Isolate the module-global handler between tests."""
    from app import shutdown as sd

    prior = sd._handler
    sd._handler = None
    yield sd
    sd._handler = prior


@pytest.mark.asyncio
async def test_shutdown_happy_path_triggers_handler_and_audits(
    app, client, _clean_shutdown_handler
):
    sd = _clean_shutdown_handler
    calls = []
    sd.register_shutdown_handler(lambda: calls.append("quit"))
    audit = make_audit_logger()
    app.state.audit_logger = audit

    r = await client.post("/api/control/shutdown", json={"confirm": "QUIT"})

    assert r.status_code == 200, r.text
    assert r.json() == {"status": "shutting_down", "ok": True}
    assert calls == ["quit"]  # the same lever the tray flips
    assert len(audit.records) == 1
    row = audit.records[0]
    assert row["action"] == "APP_SHUTDOWN_VIA_UI"
    assert row["user"] == "operator"


@pytest.mark.asyncio
async def test_shutdown_wrong_confirm_returns_400_no_side_effects(
    app, client, _clean_shutdown_handler
):
    sd = _clean_shutdown_handler
    calls = []
    sd.register_shutdown_handler(lambda: calls.append("quit"))
    audit = make_audit_logger()
    app.state.audit_logger = audit

    # Lowercase / missing confirm both fail the gate.
    r1 = await client.post("/api/control/shutdown", json={"confirm": "quit"})
    r2 = await client.post("/api/control/shutdown", json={})

    assert r1.status_code == 400
    assert r2.status_code == 400
    assert calls == []
    assert audit.records == []


@pytest.mark.asyncio
async def test_shutdown_without_handler_returns_503_and_never_audits(
    app, client, _clean_shutdown_handler
):
    # No handler registered (headless/cloud boot): the endpoint reports it
    # honestly and leaves NO "app quit" row in the compliance trail.
    audit = make_audit_logger()
    app.state.audit_logger = audit

    r = await client.post("/api/control/shutdown", json={"confirm": "QUIT"})

    assert r.status_code == 503
    assert "no shutdown handler" in r.json()["detail"]
    assert audit.records == []
