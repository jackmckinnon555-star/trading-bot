"""P.91 Batch 5 — report-email recipients are the operator's to set.

`settings.email_reports_to` shipped with two hardcoded addresses and had NO
writer anywhere in the app: an operator connecting their own account could
not redirect their own reports without editing an env var and relaunching.
It is now persisted in engine_state and replayed onto settings at boot, the
same shape `mode` uses.

POST, not PUT: `app/main.py` CORS `allow_methods` is
["GET","POST","DELETE","OPTIONS"], so a PUT would die in the browser
preflight before reaching the router.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api.settings import (
    EMAIL_RECIPIENTS_KEY,
    EmailRecipientsIn,
    apply_persisted_email_recipients,
    get_email_recipients,
    parse_email_recipients,
    set_email_recipients,
)

# A stand-in for "whatever `settings.email_reports_to` happens to hold" —
# these tests exercise the persistence/replay wiring, not the shipped
# default (which is now empty; see tests/unit/test_shipped_defaults_honest.py).
DEFAULTS = "configured-a@example.com,configured-b@example.com"


class _Repo:
    def __init__(self, store=None, *, set_raises=False):
        self.store = dict(store or {})
        self.set_raises = set_raises

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value):
        if self.set_raises:
            raise RuntimeError("db down")
        self.store[key] = value


class _Audit:
    def __init__(self):
        self.rows = []

    async def record(self, *, action, user, payload):
        self.rows.append((action, user, payload))


def _req(*, repo, settings, audit=None):
    return SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                settings=settings, engine_state_repo=repo, audit_logger=audit
            )
        )
    )


def _settings(email=DEFAULTS):
    return SimpleNamespace(
        email_reports_to=email, smtp_host="smtp.gmail.com", smtp_port=587
    )


# ───────────────────────────── parsing ─────────────────────────────

def test_parse_splits_trims_and_dedupes():
    got = parse_email_recipients(" contact3@example.com , contact16@example.com ,contact3@example.com , ")
    assert got == ["contact3@example.com", "contact16@example.com"]


def test_parse_accepts_a_list():
    assert parse_email_recipients(["contact3@example.com", "contact10@example.com"]) == [
        "contact3@example.com",
        "contact10@example.com",
    ]


def test_parse_empty_is_empty_list():
    assert parse_email_recipients("") == []
    assert parse_email_recipients(None) == []
    assert parse_email_recipients("  ,  ,") == []


@pytest.mark.parametrize(
    "bad",
    [
        "notanemail",           # no @
        "a@@x.com",             # two @
        "a@localhost",          # no dot in domain
        "a contact4@example.com",            # whitespace
        "@x.com",               # no local part
        "a@.com",               # leading dot
        "a@x.",                 # trailing dot
    ],
)
def test_parse_rejects_malformed(bad):
    with pytest.raises(ValueError):
        parse_email_recipients(bad)


def test_parse_caps_the_list():
    many = ",".join(f"a{i}@x.com" for i in range(11))
    with pytest.raises(ValueError):
        parse_email_recipients(many)


# ───────────────────────────── endpoints ─────────────────────────────

@pytest.mark.asyncio
async def test_get_falls_back_to_config_default():
    out = await get_email_recipients(_req(repo=_Repo(), settings=_settings()))
    assert out.source == "config_default"
    assert out.recipients == DEFAULTS.split(",")
    # No SMTP creds stored in the test env -> delivery is honestly OFF.
    assert out.email_enabled is False


@pytest.mark.asyncio
async def test_post_persists_and_applies_immediately():
    repo, st, audit = _Repo(), _settings(), _Audit()
    out = await set_email_recipients(
        EmailRecipientsIn(recipients="contact17@example.com, contact18@example.com"),
        _req(repo=repo, settings=st, audit=audit),
    )
    assert out.recipients == ["contact17@example.com", "contact18@example.com"]
    assert out.source == "persisted"
    assert repo.store[EMAIL_RECIPIENTS_KEY] == "contact17@example.com,contact18@example.com"
    # applied to the live settings object -> next report write uses it
    assert st.email_reports_to == "contact17@example.com,contact18@example.com"
    assert audit.rows and audit.rows[0][0] == "REPORT_EMAIL_RECIPIENTS_CHANGED"


@pytest.mark.asyncio
async def test_post_then_get_round_trips():
    repo, st = _Repo(), _settings()
    await set_email_recipients(
        EmailRecipientsIn(recipients=["contact17@example.com"]),
        _req(repo=repo, settings=st),
    )
    out = await get_email_recipients(_req(repo=repo, settings=st))
    assert out.recipients == ["contact17@example.com"]
    assert out.source == "persisted"


@pytest.mark.asyncio
async def test_post_rejects_malformed_with_400():
    with pytest.raises(HTTPException) as ei:
        await set_email_recipients(
            EmailRecipientsIn(recipients="not-an-email"),
            _req(repo=_Repo(), settings=_settings()),
        )
    assert ei.value.status_code == 400


@pytest.mark.asyncio
async def test_post_without_engine_state_is_503_not_a_silent_noop():
    with pytest.raises(HTTPException) as ei:
        await set_email_recipients(
            EmailRecipientsIn(recipients="contact17@example.com"),
            _req(repo=None, settings=_settings()),
        )
    assert ei.value.status_code == 503


@pytest.mark.asyncio
async def test_empty_list_is_a_real_choice_not_a_fallback():
    """Clearing the field means 'stop emailing reports'. It must NOT quietly
    resurrect the two addresses that shipped in config."""
    repo, st = _Repo(), _settings()
    out = await set_email_recipients(
        EmailRecipientsIn(recipients=""), _req(repo=repo, settings=st)
    )
    assert out.recipients == []
    assert out.email_enabled is False
    assert st.email_reports_to == ""
    applied = await apply_persisted_email_recipients(_settings(), repo)
    assert applied == []


# ───────────────────────────── boot replay ─────────────────────────────

@pytest.mark.asyncio
async def test_boot_replay_applies_persisted_over_config_default():
    repo = _Repo({EMAIL_RECIPIENTS_KEY: "contact17@example.com"})
    st = _settings()
    applied = await apply_persisted_email_recipients(st, repo)
    assert applied == ["contact17@example.com"]
    assert st.email_reports_to == "contact17@example.com"


@pytest.mark.asyncio
async def test_boot_replay_keeps_config_default_when_nothing_persisted():
    st = _settings()
    applied = await apply_persisted_email_recipients(st, _Repo())
    assert applied == DEFAULTS.split(",")
    assert st.email_reports_to == DEFAULTS


@pytest.mark.asyncio
async def test_boot_replay_survives_a_corrupt_row():
    """A bad persisted value must leave reports going SOMEWHERE rather than
    nowhere — and must never raise into the boot path."""
    repo = _Repo({EMAIL_RECIPIENTS_KEY: "garbage-not-an-email"})
    st = _settings()
    applied = await apply_persisted_email_recipients(st, repo)
    assert applied == DEFAULTS.split(",")
    assert st.email_reports_to == DEFAULTS


@pytest.mark.asyncio
async def test_boot_replay_survives_a_read_failure():
    class _Boom:
        async def get(self, key):
            raise RuntimeError("db down")

    st = _settings()
    applied = await apply_persisted_email_recipients(st, _Boom())
    assert applied == DEFAULTS.split(",")


@pytest.mark.asyncio
async def test_boot_replay_no_repo_is_a_noop():
    st = _settings()
    assert await apply_persisted_email_recipients(st, None) == DEFAULTS.split(",")
