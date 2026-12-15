"""P.107 — the payload fields the operator-facing surfaces were missing.

Each of these was a real value the backend already had and never shipped,
so the UI either guessed, hardcoded a constant, or said nothing:

1. The dead-man's switch wrote `external_heartbeat_ok` / `_last` to
   app.state on every 60-second cycle since P.104 and NOTHING read them.
   The one alert path that survives this machine dying had no status
   anywhere in the app.
2. The account-probe stamp expires after 24h (`LIVE_PROFILE_MAX_AGE_S`),
   which is the ONE way the account gate goes red with no operator
   mistake. The payload carried a raw ISO string and no age, so nothing
   could count down to it.
3. The quiz grader is an exact string match after lowercasing and
   stripping spaces, and the questions shipped with no format guidance at
   all — so "1" fails for "1%" with no way to know why.
4. Two ADDRESSES were masked like passwords, hiding the typo in the one
   field that decides whether an alert reaches a human.
"""
from __future__ import annotations

import inspect

import pytest


# ───────────── 1. the dead-man's switch has a status ─────────────


def test_health_summary_ships_the_external_heartbeat_state():
    from app.api import health as health_mod

    src = inspect.getsource(health_mod)
    assert '"external_heartbeat": {' in src
    assert '"ok": getattr(state, "external_heartbeat_ok", None)' in src
    assert '"last": getattr(state, "external_heartbeat_last", None)' in src


def test_a_configured_but_failing_heartbeat_colours_the_badge():
    # None = not configured, which is the DEFAULT and not a fault. Only an
    # explicit False (the URL is set and the ping is failing) is amber:
    # believing something off-box is watching when it is not is worse than
    # knowing you have no dead-man's switch.
    from app.api import health as health_mod

    src = inspect.getsource(health_mod)
    i = src.index('reasons.append("external_heartbeat_failing")')
    guard = src.rindex('getattr(state, "external_heartbeat_ok", None) is False', 0, i)
    assert guard > 0, "must fire only on an explicit False, never on None"


# ───────────── 2. the account stamp counts down ─────────────


@pytest.mark.asyncio
async def test_account_block_reports_the_stamp_age_and_its_limit():
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from app.lifespan import LIVE_PROFILE_MAX_AGE_S
    from app.modules.executor.live_readiness import _account_block

    at = (datetime.now(UTC) - timedelta(hours=3)).isoformat()

    class _ES:
        async def get(self, k):
            return {"at": at, "profile": {"account_last4": "1234"}}

    out = await _account_block(SimpleNamespace(alpaca=None, engine_state_repo=_ES()))
    assert out["source"] == "verified_snapshot"
    # ~3h old, and the limit comes from the backend so the UI never
    # hardcodes a constant that could drift from the gate.
    assert 10_000 < out["age_s"] < 11_800
    assert out["max_age_s"] == float(LIVE_PROFILE_MAX_AGE_S)


@pytest.mark.asyncio
async def test_an_unparseable_stamp_leaves_the_age_unknown_not_zero():
    from types import SimpleNamespace

    from app.modules.executor.live_readiness import _account_block

    class _ES:
        async def get(self, k):
            return {"at": "not-a-timestamp", "profile": {"account_last4": "1234"}}

    out = await _account_block(SimpleNamespace(alpaca=None, engine_state_repo=_ES()))
    # None → the UI omits the countdown rather than claiming it is fresh.
    assert out["age_s"] is None
    assert out["profile"] is not None


# ───────────── 3. the quiz says what SHAPE it wants ─────────────


def test_every_question_carries_a_format_hint():
    from app.modules.executor.live_quiz import QUESTIONS, public_questions

    pub = public_questions()
    assert len(pub) == len(QUESTIONS)
    for row in pub:
        assert row.get("hint"), f"{row['id']} has no format hint"


def test_no_hint_leaks_its_own_answer():
    # The hint describes the FORMAT. An example that happened to equal the
    # answer would turn the gate into a copy-paste exercise.
    from app.modules.executor.live_quiz import QUESTIONS, normalize

    for q in QUESTIONS:
        assert normalize(q.answer) not in normalize(q.hint), q.id


def test_public_questions_still_never_ship_the_answer():
    from app.modules.executor.live_quiz import public_questions

    for row in public_questions():
        assert set(row) == {"id", "q", "hint"}


# ───────────── 4. addresses are not secrets ─────────────


def test_the_two_alert_addresses_are_echoed_not_masked():
    from app.modules.secrets import NON_SECRET_NAMES, NO_PREVIEW_NAMES

    # Masked as passwords, a typo in the address that receives every
    # CRITICAL alert was invisible — "••••.com" cannot confirm it.
    assert "email_alerts_to" in NON_SECRET_NAMES
    assert "smtp_user" in NON_SECRET_NAMES
    # The App Password stays a secret.
    assert "smtp_password" not in NON_SECRET_NAMES
    assert "ntfy_topic" in NO_PREVIEW_NAMES


# ───────────── 5. a save must not need a fully-wired app.state ─────────────


def test_the_live_key_mode_read_is_defensive():
    # The P.107 live-key-swap notice reads settings.mode off app.state. A
    # credential save must never FAIL because a state object is missing —
    # dashboard-only boots and every test double hit exactly that.
    from app.api import settings as settings_mod

    src = inspect.getsource(settings_mod.store_credentials)
    assert 'getattr(getattr(request.app.state, "settings", None), "mode", "")' in src
    assert "request.app.state.settings" not in src
