"""P.103 round 25 — the operator-facing surfaces after reviewing the
round-23/24 work.

API-2  POST /api/control/restart answered 200 after tearing the engine down
       and failing to rebuild it.
API-3  POST /api/control/kill claimed "paused": true with no orchestrator to
       pause — the rebuild window round 23 opened.
API-5  /api/health/summary read the kill switch off the engine alone, so a
       failed rebuild left it answering kill_switch_engaged: false while
       /api/health/kill-reason said the switch was engaged.
FE-2   A DATA_FEED_RECOVERED the feed row itself renders as "not judged"
       still closed the open "market data degraded" incident.

Every test fails on the round-24 code for the reason in its docstring.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException


# ─────────────────────────── API-2 ───────────────────────────


@pytest.mark.asyncio
async def test_restart_answers_503_when_the_rebuild_failed(monkeypatch):
    """The teardown always runs first, so a failed rebuild leaves nothing
    trading. Round 24 answered 200 with `ok: false` in a body the RESTART
    ENGINE button discards."""
    import app.api.settings as settings_mod

    async def _fake(_request):
        return {"ok": False, "rebuilt": False, "reason": "demo_rebuild_failed: boom"}

    monkeypatch.setattr(settings_mod, "soft_restart", _fake)
    with pytest.raises(HTTPException) as ei:
        await settings_mod.restart_engine(SimpleNamespace())  # type: ignore[arg-type]
    assert ei.value.status_code == 503
    assert ei.value.detail["reason"].startswith("demo_rebuild_failed")


@pytest.mark.asyncio
async def test_pin_restart_still_answers_the_body_when_the_rebuild_worked(monkeypatch):
    """pin — a successful restart is unchanged."""
    import app.api.settings as settings_mod

    async def _fake(_request):
        return {"ok": True, "rebuilt": True, "broker": "demo"}

    monkeypatch.setattr(settings_mod, "soft_restart", _fake)
    out = await settings_mod.restart_engine(SimpleNamespace())  # type: ignore[arg-type]
    assert out == {"ok": True, "rebuilt": True, "broker": "demo"}


# ─────────────────────────── API-5 ───────────────────────────


async def _summary(state):
    from app.api.health import build_health_summary

    return await build_health_summary(state)


class _Kill:
    killed = True
    reason = "operator_kill_via_ui"


@pytest.mark.asyncio
async def test_health_summary_reports_an_engaged_switch_with_no_engine():
    """A rebuild that failed leaves an ENGAGED switch on app.state and no
    engine. Round 24 read the switch off the engine only and answered
    kill_switch_engaged: false — the opposite of /api/health/kill-reason."""
    state = SimpleNamespace(engine=None, kill_switch=_Kill())
    out = await _summary(state)
    assert out["kill_switch_engaged"] is True
    assert "kill_switch_engaged" in out["reasons"]


@pytest.mark.asyncio
async def test_pin_health_summary_still_reports_no_kill_when_nothing_is_engaged():
    """pin — with no engine and no engaged switch it still answers false."""
    state = SimpleNamespace(engine=None, kill_switch=SimpleNamespace(killed=False))
    out = await _summary(state)
    assert out["kill_switch_engaged"] is False


# ─────────────────────────── FE-2 ───────────────────────────


class _Incidents:
    """Records what the ingest asked of the incident repo."""

    def __init__(self):
        self.resolved: list[str] = []
        self.upserted: list[str] = []

    async def auto_resolve(self, *, recovery_action, payload=None):
        self.resolved.append(recovery_action)

    async def upsert_occurrence(self, *, action, payload=None):
        self.upserted.append(action)
        return "fp"

    async def open_count(self):
        return 0


class _Sink:
    async def critical_action(self, *a, **kw):
        return None

    async def warn(self, *a, **kw):
        return None


async def _ingest(state, action, payload):
    from app.modules.ops.incident_ingest import make_critical_audit_fanout

    hook = make_critical_audit_fanout(
        state=state, incident_repo=state.incident_repo, alert_sink=_Sink(),
    )
    await hook(action, payload)


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["market_closed", "opening_minutes"])
async def test_a_not_judged_feed_recovery_leaves_the_degraded_incident_open(why):
    """The 16:00 clock flip (and the open's first 10 minutes) write a
    DATA_FEED_RECOVERED that says nothing about the stream — the feed row
    renders it as "not judged". Round 24 still closed the open outage."""
    repo = _Incidents()
    state = SimpleNamespace(incident_repo=repo, open_incidents=1)
    await _ingest(state, "DATA_FEED_RECOVERED", {"stream_not_judged": why})
    assert repo.resolved == []


@pytest.mark.asyncio
async def test_pin_a_real_feed_recovery_still_closes_the_degraded_incident():
    """pin — a recovery whose payload does not say the stream went unjudged
    still resolves the incident."""
    repo = _Incidents()
    state = SimpleNamespace(incident_repo=repo, open_incidents=1)
    await _ingest(state, "DATA_FEED_RECOVERED", {"core_stream_stopped": False})
    assert repo.resolved == ["DATA_FEED_RECOVERED"]


# ─────────────────────────── API-3 ───────────────────────────


@pytest.mark.asyncio
async def test_a_kill_with_no_engine_to_pause_does_not_claim_it_paused():
    """Round 23 made a KILL during a rebuild engage the switch it can
    reach, which is right — but the response still reported `"paused": true`
    although there was no orchestrator to pause.

    Scope note: only the flag is fixed. The note's prose still reads as the
    common case ("the engine is paused"); rewording it conditionally would
    make ~40 existing kill pins — which pass no orchestrator purely as a
    test shorthand for an ordinary kill — assert a rebuild that is not
    happening in the scenario they model. Recorded as a residual."""
    from app.api.control import kill as kill_endpoint

    from tests.unit.test_p501_review13_kill import _Audit, _request

    class _Ks:
        killed = True

        async def engage(self, **kw):
            return {"orders_canceled": 0, "positions_closed": 0, "unverified": 2,
                    "own_rows": 2}

    req = _request(kill_switch=_Ks(), orchestrator=None, audit_logger=_Audit())
    body = await kill_endpoint(req)
    assert body["paused"] is False
    assert body["complete"] is False
