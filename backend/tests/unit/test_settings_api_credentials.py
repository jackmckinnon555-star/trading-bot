"""P.72 lock-in — /api/settings/credentials secret-safety coverage.

The settings router promises: "this router NEVER returns plaintext
credential values" (settings.py module docstring). settings.py is 1,262
LOC with ~1 pre-existing test, so this file pins the security contract:
list/store/delete never echo a secret, previews are last-4-only, audit
rows are redacted, and the name allowlist holds.

Handler-direct harness; the OS keychain is replaced by an in-memory
FakeKeyring via `secrets._keyring` so the REAL store/get/list_status
logic (including empty-value deletion + preview shaping) is exercised.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.api.settings import (
    CredentialIn,
    CredentialsBulkIn,
    delete_credential,
    list_credentials,
    store_credentials,
)
from app.modules import secrets


class _KeyringErrors:
    class PasswordDeleteError(Exception):
        pass


class FakeKeyring:
    """In-memory keyring matching the surface secrets.py touches."""

    errors = _KeyringErrors

    def __init__(self):
        self.store: dict[tuple[str, str], str] = {}

    def set_password(self, service, key, value):
        self.store[(service, key)] = value

    def get_password(self, service, key):
        return self.store.get((service, key))

    def delete_password(self, service, key):
        if (service, key) not in self.store:
            raise _KeyringErrors.PasswordDeleteError(key)
        del self.store[(service, key)]

    def get_keyring(self):
        return self  # type name "FakeKeyring" — not fail/null → probe runs


@pytest.fixture
def fake_keyring(monkeypatch) -> FakeKeyring:
    kr = FakeKeyring()
    monkeypatch.setattr(secrets, "_keyring", lambda: kr)
    return kr


class FakeAudit:
    def __init__(self):
        self.rows: list[tuple[str, dict]] = []

    async def record(self, *, action: str, user: str, payload: dict):
        self.rows.append((action, payload))


def _request(audit=None) -> SimpleNamespace:
    # No anthropic recorder / market_data — the anthropic hot-swap path is
    # covered by the P.53 tests; these cases avoid anthropic_key.
    state = SimpleNamespace(audit_logger=audit)
    return SimpleNamespace(app=SimpleNamespace(state=state))


def _bulk(**named_values: str) -> CredentialsBulkIn:
    return CredentialsBulkIn(
        items=[CredentialIn(name=n, value=v) for n, v in named_values.items()]
    )


# ─────────────────────────── list ───────────────────────────


@pytest.mark.asyncio
async def test_list_empty_keychain_all_unset(fake_keyring):
    out = await list_credentials()
    assert out.keychain_ok is True
    names = {c.name for c in out.credentials}
    assert {"alpaca_key", "alpaca_secret", "anthropic_key"} <= names
    assert all(c.is_set is False and c.preview is None for c in out.credentials)


@pytest.mark.asyncio
async def test_list_never_echoes_the_stored_value(fake_keyring):
    secret_value = "PKSUPERSECRETVALUE12345678"
    await store_credentials(_bulk(alpaca_key=secret_value), _request())
    out = await list_credentials()
    by_name = {c.name: c for c in out.credentials}
    assert by_name["alpaca_key"].is_set is True
    assert by_name["alpaca_key"].preview == "…5678"
    # THE contract: the plaintext value appears nowhere in the response.
    serialized = json.dumps(out.model_dump())
    assert secret_value not in serialized
    assert secret_value[:-4] not in serialized


@pytest.mark.asyncio
async def test_short_value_preview_is_generic_not_the_value(fake_keyring):
    await store_credentials(_bulk(flexis_key="abc"), _request())
    out = await list_credentials()
    by_name = {c.name: c for c in out.credentials}
    # A <4-char secret must not leak through the preview either.
    assert by_name["flexis_key"].preview == "set"
    assert "abc" not in json.dumps(out.model_dump())


# ─────────────────────────── store ───────────────────────────


def test_unknown_credential_name_rejected_by_schema():
    with pytest.raises(ValidationError):
        CredentialIn(name="evil_key", value="x")  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_store_503_when_keychain_unavailable(monkeypatch):
    monkeypatch.setattr(
        secrets, "keychain_available", lambda: (False, "fail-backend")
    )
    with pytest.raises(HTTPException) as exc:
        await store_credentials(_bulk(alpaca_key="x"), _request())
    assert exc.value.status_code == 503


@pytest.mark.asyncio
async def test_store_strips_whitespace_and_round_trips(fake_keyring):
    body = await store_credentials(
        _bulk(finnhub_key="  keyWithSpaces1234  "), _request()
    )
    assert body["ok"] is True and body["stored"] == ["finnhub_key"]
    assert secrets.get("default", "finnhub_key") == "keyWithSpaces1234"


@pytest.mark.asyncio
async def test_store_empty_value_deletes_the_credential(fake_keyring):
    await store_credentials(_bulk(smtp_password="apppassword12345"), _request())
    assert secrets.get("default", "smtp_password") == "apppassword12345"
    await store_credentials(_bulk(smtp_password=""), _request())
    assert secrets.get("default", "smtp_password") is None
    out = await list_credentials()
    by_name = {c.name: c for c in out.credentials}
    assert by_name["smtp_password"].is_set is False


@pytest.mark.asyncio
async def test_store_audit_row_is_redacted_never_full_value(fake_keyring):
    audit = FakeAudit()
    secret_value = "SK-VERY-SECRET-9876"
    await store_credentials(
        _bulk(alpaca_secret=secret_value, alpaca_data_plan="BASIC"),
        _request(audit=audit),
    )
    by_key = {p["key"]: (a, p) for a, p in audit.rows}
    action, payload = by_key["alpaca_secret"]
    assert action == "CREDENTIAL_CHANGED"
    assert payload["redacted_value"] == "…9876"
    assert secret_value not in json.dumps(payload)
    # Non-secret plan strings are logged verbatim by design.
    assert by_key["alpaca_data_plan"][1]["redacted_value"] == "BASIC"


@pytest.mark.asyncio
async def test_live_slot_secret_is_redacted_too(fake_keyring):
    """P.91 — the LIVE-slot key is a secret like any other: last-4 only."""
    audit = FakeAudit()
    await store_credentials(
        _bulk(alpaca_live_key="AKLIVEKEY0000WXYZ", alpaca_live_secret="LIVESECRETABCD"),
        _request(audit=audit),
    )
    by_key = {p["key"]: (a, p) for a, p in audit.rows}
    assert by_key["alpaca_live_key"][1]["redacted_value"] == "…WXYZ"
    assert by_key["alpaca_live_secret"][1]["redacted_value"] == "…ABCD"
    dumped = json.dumps([p for _, p in audit.rows])
    assert "AKLIVEKEY0000WXYZ" not in dumped
    assert "LIVESECRETABCD" not in dumped


@pytest.mark.asyncio
async def test_store_broker_key_flags_restart_needed(fake_keyring):
    body = await store_credentials(_bulk(alpaca_key="PKNEWKEY0001"), _request())
    assert body["restart_recommended"] is True
    assert "restart" in body["note"].lower()
    # SMTP creds don't touch the broker stack — no restart nudge.
    body = await store_credentials(_bulk(smtp_user="contact19@example.com"), _request())
    assert body["restart_recommended"] is False


# ─────────────────────────── delete ───────────────────────────


@pytest.mark.asyncio
async def test_delete_endpoint_removes_and_validates_name(fake_keyring):
    await store_credentials(_bulk(polygon_news_key="pk1234567890"), _request())
    body = await delete_credential("polygon_news_key", _request())
    assert body["ok"] is True and body["deleted"] == "polygon_news_key"
    assert secrets.get("default", "polygon_news_key") is None

    with pytest.raises(HTTPException) as exc:
        await delete_credential("not_a_credential", _request())
    assert exc.value.status_code == 400


@pytest.mark.asyncio
async def test_delete_runs_the_same_post_change_hooks_as_store(fake_keyring):
    """P.91 review B2-06 — the UI's per-field 'Clear' buttons use DELETE.
    Clearing the Slack webhook / alert e-mail must hot-swap the running
    AlertSink + drop the alert_channel_verified stamp; clearing the LIVE
    key must drop live_key_verified + invalidate the shared lock; and every
    delete lands a redacted CREDENTIAL_CHANGED audit row — exactly like a
    POST of an empty value (which is what it now delegates to)."""

    class _ES:
        def __init__(self):
            self.d = {"alert_channel_verified": {"channel": "slack"},
                      "live_key_verified": {"key_last4": "ABCD"}}

        async def set(self, k, v):
            self.d[k] = v

        async def get(self, k):
            return self.d.get(k)

    class _Lock:
        def __init__(self):
            self.n = 0

        def invalidate(self):
            self.n += 1

    audit, es, lock = FakeAudit(), _ES(), _Lock()
    sink = SimpleNamespace(slack_webhook_url="https://hooks/old", email_alerts_to="contact20@example.com")
    state = SimpleNamespace(audit_logger=audit, engine_state_repo=es, live_lock=lock,
                            alert_sink=sink)
    req = SimpleNamespace(app=SimpleNamespace(state=state))

    await store_credentials(_bulk(slack_alerts_webhook="https://hooks/old",
                                  alpaca_live_key="LIVEKEY1234567890"), req)
    # store already reset the stamps → re-seed them to prove DELETE resets too
    es.d["alert_channel_verified"] = {"channel": "slack"}
    es.d["live_key_verified"] = {"key_last4": "7890"}
    audit.rows.clear()
    lock.n = 0

    out = await delete_credential("slack_alerts_webhook", req)
    assert out["ok"] is True
    assert sink.slack_webhook_url is None, "sink kept posting to a cleared webhook"
    assert es.d["alert_channel_verified"] is None
    assert secrets.get("default", "slack_alerts_webhook") is None

    out2 = await delete_credential("alpaca_live_key", req)
    assert out2["ok"] is True and out2["restart_recommended"] is True
    assert es.d["live_key_verified"] is None
    assert lock.n == 1, "shared lock not invalidated on LIVE-key clear"

    acts = [(a, p["key"], p["redacted_value"]) for a, p in audit.rows if a == "CREDENTIAL_CHANGED"]
    assert ("CREDENTIAL_CHANGED", "slack_alerts_webhook", "(empty)") in acts
    assert ("CREDENTIAL_CHANGED", "alpaca_live_key", "(empty)") in acts
    # never the value itself
    assert all("LIVEKEY" not in json.dumps(p) and "hooks/old" not in json.dumps(p)
               for _, p in audit.rows)
