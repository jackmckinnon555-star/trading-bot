"""P.91 — the in-app writers for the six-gate lock (`/api/live-readiness/*`).

  * POST /arm-today writes today's unlock flag + audits + flips gate 3
  * POST /disarm removes it
  * POST /live-trading-enabled needs the exact typed phrase to turn ON,
    persists engine_state.live_trading_enabled, audits, flips gate 1;
    OFF needs no phrase
  * GET /quiz never leaks answers; POST /quiz grades server-side, ALL
    five correct writes the quiz flag (gate 4) + audits PASSED, a miss
    audits FAILED with no answers in the payload
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app import paths


@pytest.fixture(autouse=True)
def _flag_isolation(monkeypatch):
    import app.modules.executor.live_trading_lock as ltl

    monkeypatch.setattr(ltl, "KILL_FLAG", None)
    monkeypatch.setattr(ltl, "UNLOCK_FLAG", None)
    monkeypatch.setattr(ltl, "QUIZ_FLAG", None)
    monkeypatch.delenv("LIVE_TRADING_ENABLED", raising=False)


async def _audit_actions(app) -> list[str]:
    rows = await app.state.audit_repo.recent(limit=50)
    return [r.action for r in rows]


def _gate(body: dict, key: str) -> dict:
    return next(g for g in body["lock"]["gates"] if g["key"] == key)


@pytest.mark.asyncio
async def test_arm_today_writes_flag_and_flips_gate_three(app, client):
    r = await client.post("/api/live-readiness/arm-today")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    # The arm flag is keyed to the ET trading day (P.95), not the machine's
    # local date — comparing to date.today() failed every night between ET
    # midnight and local midnight.
    from app.modules.executor.live_trading_lock import et_today

    assert body["armed_for"] == et_today().isoformat()
    assert paths.unlock_flag_path().read_text().strip() == et_today().isoformat()
    assert _gate(body, "unlock_flag")["passing"] is True
    acts = await _audit_actions(app)
    assert "LIVE_ARMED_FOR_TODAY" in acts

    r = await client.post("/api/live-readiness/disarm")
    assert r.status_code == 200
    assert not paths.unlock_flag_path().exists()
    assert _gate(r.json(), "unlock_flag")["passing"] is False
    assert "LIVE_DISARMED" in await _audit_actions(app)


@pytest.mark.asyncio
async def test_enable_toggle_requires_typed_phrase_and_persists(app, client):
    r = await client.post("/api/live-readiness/live-trading-enabled",
                          json={"enabled": True, "typed": "enable live"})
    assert r.status_code == 400
    assert r.json()["detail"]["error"] == "typed_confirm_required"
    assert await app.state.engine_state_repo.get("live_trading_enabled") is None

    r = await client.post("/api/live-readiness/live-trading-enabled",
                          json={"enabled": True, "typed": "ENABLE LIVE"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["enabled"] is True
    persisted = await app.state.engine_state_repo.get("live_trading_enabled")
    assert persisted["enabled"] is True
    # P.105 A — the row carries WHEN, so "enabled since" is recoverable. It
    # lives in the per-user database, outside the install directory, which is
    # what makes enabling LIVE a once-per-machine act that survives upgrades.
    assert isinstance(persisted.get("at"), str) and persisted["at"]
    assert _gate(body, "env")["passing"] is True
    assert _gate(body, "env")["detail"] == "in-app toggle"
    assert _gate(body, "env")["unreadable"] is False
    assert "LIVE_TRADING_TOGGLED" in await _audit_actions(app)

    # OFF needs no typed phrase.
    r = await client.post("/api/live-readiness/live-trading-enabled",
                          json={"enabled": False})
    assert r.status_code == 200
    assert _gate(r.json(), "env")["passing"] is False
    persisted = await app.state.engine_state_repo.get("live_trading_enabled")
    assert persisted["enabled"] is False


@pytest.mark.asyncio
async def test_quiz_get_never_leaks_answers_and_post_grades(app, client):
    from app.modules.executor.live_quiz import QUESTIONS

    r = await client.get("/api/live-readiness/quiz")
    assert r.status_code == 200
    qs = r.json()["questions"]
    assert len(qs) == 5
    text = r.text.lower()
    for token in ("15:55", "-5%", "1%"):
        assert token not in text
    assert all(set(q) == {"id", "q"} for q in qs)

    # One wrong → FAILED, no flag, explanation for the wrong one only.
    answers = {q.id: q.answer for q in QUESTIONS}
    answers["eod_flatten"] = "16:00"
    r = await client.post("/api/live-readiness/quiz", json={"answers": answers})
    assert r.status_code == 200
    body = r.json()
    assert body["passed"] is False and body["correct"] == 4
    wrong = next(x for x in body["results"] if x["id"] == "eod_flatten")
    assert wrong["correct"] is False and "explain" in wrong
    right = next(x for x in body["results"] if x["id"] == "risk_per_trade")
    assert right["correct"] is True and "explain" not in right
    assert not paths.quiz_completed_path().exists()
    assert "LIVE_QUIZ_FAILED" in await _audit_actions(app)

    # All correct (case/space-insensitive) → flag written, gate 4 passes.
    answers = {q.id: q.answer.upper().replace(" ", "  ") for q in QUESTIONS}
    r = await client.post("/api/live-readiness/quiz", json={"answers": answers})
    body = r.json()
    assert body["passed"] is True and body["correct"] == 5
    assert paths.quiz_completed_path().exists()
    ts = datetime.fromisoformat(paths.quiz_completed_path().read_text().strip())
    assert datetime.now(UTC) - ts < timedelta(minutes=5)
    assert _gate(body, "quiz")["passing"] is True
    assert "LIVE_QUIZ_PASSED" in await _audit_actions(app)
