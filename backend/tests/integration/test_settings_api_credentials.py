"""P.72 audit — credential endpoints in app/api/settings.py.

Why this coverage exists: the Settings drawer is the ONLY sanctioned
write path for broker/LLM keys, and the router's contract is explicit —
"this router NEVER returns plaintext credential values. Only the last 4
characters are echoed as a preview." A regression here silently leaks
key material into HTTP responses (and from there into browser devtools,
proxies, and logs). These tests pin down:

  - GET /api/settings/credentials and the POST response never echo a
    stored secret value, under any of the endpoints' response shapes;
  - the masking format is consistent ("…" + last-4 when len >= 4,
    literal "set" for shorter values, None when unset);
  - whitespace-only values are sanitized (stripped -> treated as a
    delete), and padded values are stripped before storage;
  - a partial POST updates only the named keys (no clobbering);
  - malformed bodies fail with 4xx validation errors, never 500;
  - DELETE removes a single credential and rejects unknown names;
  - POST fails closed (503) when the OS keychain backend is unusable.

Isolation: `secrets._keyring()` is the module's lazy-import seam. An
autouse fixture swaps in an in-memory keyring BEFORE the conftest `app`
fixture runs lifespan, so tests never touch the real Windows Credential
Manager (and never see the operator's actual keys).

soft_restart / engine rebuilds are covered elsewhere — these tests only
POST keys that set `restart_recommended` without triggering a rebuild
(the auto-rebuild path fires solely on a non-empty `anthropic_key`,
which is deliberately avoided here).
"""
from __future__ import annotations

import pytest


# Full lifespan boot runs per test (the conftest `app` fixture) and takes
# ~20s on a cold Windows run — the suite-default 30s pytest-timeout is too
# tight for the first test's import cascade, so raise it for this module.
pytestmark = [pytest.mark.asyncio, pytest.mark.timeout(120)]

CRED_URL = "/api/settings/credentials"
SERVICE_ID = "com.tra-trading.desktop"


# ───────────────────────── in-memory keyring ─────────────────────────


class _Errors:
    class PasswordDeleteError(Exception):
        pass


class InMemoryKeyring:
    """Mimics the surface of the `keyring` package that app.modules.secrets
    uses: set/get/delete_password, get_keyring (for the availability probe),
    and an `errors` namespace with PasswordDeleteError."""

    errors = _Errors

    def __init__(self) -> None:
        self.storage: dict[tuple[str, str], str] = {}

    def set_password(self, service: str, username: str, value: str) -> None:
        self.storage[(service, username)] = value

    def get_password(self, service: str, username: str) -> str | None:
        return self.storage.get((service, username))

    def delete_password(self, service: str, username: str) -> None:
        if (service, username) not in self.storage:
            raise _Errors.PasswordDeleteError(f"no entry for {username}")
        del self.storage[(service, username)]

    def get_keyring(self):
        class InMemoryBackend:  # name must not contain "fail"/"null"
            pass

        return InMemoryBackend()


class FailingKeyring:
    """Simulates a Linux box with no SecretService daemon: keyring falls
    back to a 'fail' backend that raises on every operation."""

    errors = _Errors

    def set_password(self, *a):
        raise RuntimeError("no keyring backend")

    def get_password(self, *a):
        raise RuntimeError("no keyring backend")

    def delete_password(self, *a):
        raise RuntimeError("no keyring backend")

    def get_keyring(self):
        class FailKeyring:  # "fail" in the name → keychain_available() False
            pass

        return FailKeyring()


@pytest.fixture(autouse=True)
def fake_keyring(monkeypatch) -> InMemoryKeyring:
    """Swap the OS keyring for an in-memory dict. Autouse so it is
    instantiated BEFORE the conftest `app` fixture (autouse fixtures are
    requested first within their scope) — lifespan's credential resolution
    must not read the developer's real Credential Manager."""
    from app.modules import secrets

    kr = InMemoryKeyring()
    monkeypatch.setattr(secrets, "_keyring", lambda: kr)
    return kr


def _by_name(body: dict) -> dict[str, dict]:
    return {c["name"]: c for c in body["credentials"]}


# ───────────────────────── no plaintext echo ─────────────────────────


async def test_stored_secret_value_is_never_echoed(client, fake_keyring):
    """Store a distinctive secret, then assert NO response body from the
    credential endpoints contains it — the core security contract."""
    sentinel = "SNTL-9f8e7d6c5b4a-PLAINTEXT-993210"

    r_post = await client.post(
        CRED_URL,
        json={"items": [{"name": "alpaca_secret", "value": sentinel}]},
    )
    assert r_post.status_code == 200
    assert r_post.json()["ok"] is True
    assert sentinel not in r_post.text

    # The value made it to (fake) keychain storage intact...
    assert fake_keyring.storage[(SERVICE_ID, "default:alpaca_secret")] == sentinel

    # ...but GET only ever shows the last-4 preview.
    r_get = await client.get(CRED_URL)
    assert r_get.status_code == 200
    assert sentinel not in r_get.text
    entry = _by_name(r_get.json())["alpaca_secret"]
    assert entry["is_set"] is True
    assert entry["preview"] == "…3210"

    # DELETE's response must not resurrect the value either.
    r_del = await client.delete(f"{CRED_URL}/alpaca_secret")
    assert r_del.status_code == 200
    assert sentinel not in r_del.text


# ───────────────────────── masking format ─────────────────────────


async def test_preview_mask_format_is_consistent(client):
    """Masking contract: values with len >= 4 preview as '…' + last-4
    (5 chars total); shorter values preview as the literal 'set'; unset
    credentials have preview None and is_set False."""
    r = await client.post(
        CRED_URL,
        json={
            "items": [
                {"name": "alpaca_key", "value": "AKTESTKEYABCD1234"},
                {"name": "finnhub_key", "value": "wxyz"},   # exactly 4
                {"name": "smtp_password", "value": "abc"},  # shorter than 4
            ]
        },
    )
    assert r.status_code == 200

    body = (await client.get(CRED_URL)).json()
    creds = _by_name(body)

    assert creds["alpaca_key"]["preview"] == "…1234"
    assert creds["finnhub_key"]["preview"] == "…wxyz"
    assert creds["smtp_password"]["preview"] == "set"

    # Every credential in the list obeys one of the three shapes.
    for c in body["credentials"]:
        if not c["is_set"]:
            assert c["preview"] is None
        else:
            assert c["preview"] == "set" or (
                c["preview"].startswith("…") and len(c["preview"]) == 5
            )


# ───────────────────────── sanitization ─────────────────────────


async def test_whitespace_only_value_is_sanitized_not_stored(client, fake_keyring):
    """A whitespace-only value strips to empty, which the storage layer
    treats as a delete — a blank paste in the UI must never store '   '
    as a live API key."""
    # Seed a real value first so we can watch the whitespace POST clear it.
    await client.post(
        CRED_URL, json={"items": [{"name": "finnhub_key", "value": "FH-REAL-7777"}]}
    )
    assert (SERVICE_ID, "default:finnhub_key") in fake_keyring.storage

    r = await client.post(
        CRED_URL, json={"items": [{"name": "finnhub_key", "value": "   \t  "}]}
    )
    assert r.status_code == 200

    assert (SERVICE_ID, "default:finnhub_key") not in fake_keyring.storage
    entry = _by_name((await client.get(CRED_URL)).json())["finnhub_key"]
    assert entry["is_set"] is False
    assert entry["preview"] is None


async def test_padded_value_is_stripped_before_storage(client, fake_keyring):
    """Leading/trailing whitespace (the classic copy-paste artifact) is
    stripped; the stored value and its preview reflect the bare key."""
    r = await client.post(
        CRED_URL, json={"items": [{"name": "alpaca_key", "value": "  AK-PAD-5678  \n"}]}
    )
    assert r.status_code == 200
    assert fake_keyring.storage[(SERVICE_ID, "default:alpaca_key")] == "AK-PAD-5678"
    entry = _by_name((await client.get(CRED_URL)).json())["alpaca_key"]
    assert entry["preview"] == "…5678"


# ───────────────────────── partial update ─────────────────────────


async def test_partial_update_does_not_clobber_other_keys(client, fake_keyring):
    """POSTing one key must leave every other stored credential untouched
    (full value in storage, same preview) — the Settings drawer saves
    per-field, not the whole form."""
    seed = await client.post(
        CRED_URL,
        json={
            "items": [
                {"name": "alpaca_key", "value": "AK-ORIGINAL-1111"},
                {"name": "alpaca_secret", "value": "SK-ORIGINAL-2222"},
            ]
        },
    )
    assert seed.status_code == 200
    assert set(seed.json()["stored"]) == {"alpaca_key", "alpaca_secret"}

    r = await client.post(
        CRED_URL, json={"items": [{"name": "finnhub_key", "value": "FH-NEW-3333"}]}
    )
    assert r.status_code == 200
    assert r.json()["stored"] == ["finnhub_key"]

    # Untouched keys retain their full original values in storage.
    assert fake_keyring.storage[(SERVICE_ID, "default:alpaca_key")] == "AK-ORIGINAL-1111"
    assert fake_keyring.storage[(SERVICE_ID, "default:alpaca_secret")] == "SK-ORIGINAL-2222"

    creds = _by_name((await client.get(CRED_URL)).json())
    assert creds["alpaca_key"]["preview"] == "…1111"
    assert creds["alpaca_secret"]["preview"] == "…2222"
    assert creds["finnhub_key"]["preview"] == "…3333"


# ───────────────────────── malformed bodies ─────────────────────────


async def test_malformed_bodies_return_4xx_not_500(client):
    """Validation failures must surface as 4xx — a 500 here means raw
    pydantic/keyring exceptions are leaking through the endpoint."""
    cases = [
        # (payload kwargs, description)
        (dict(content=b"{not json", headers={"Content-Type": "application/json"}),
         "invalid JSON"),
        (dict(json={}), "missing items"),
        (dict(json={"items": "nope"}), "items wrong type"),
        (dict(json={"items": [{"name": "alpaca_key"}]}), "missing value"),
        (dict(json={"items": [{"name": "not_a_credential", "value": "x"}]}),
         "unknown credential name"),
        (dict(json={"items": [{"name": "alpaca_key", "value": "x" * 1025}]}),
         "value over max_length"),
    ]
    for kwargs, why in cases:
        r = await client.post(CRED_URL, **kwargs)
        assert 400 <= r.status_code < 500, (
            f"{why}: expected 4xx, got {r.status_code}: {r.text[:200]}"
        )


# ───────────────────────── delete ─────────────────────────


async def test_delete_removes_single_credential(client, fake_keyring):
    await client.post(
        CRED_URL,
        json={
            "items": [
                {"name": "alpaca_key", "value": "AK-KEEP-0001"},
                {"name": "finnhub_key", "value": "FH-DROP-0002"},
            ]
        },
    )

    r = await client.delete(f"{CRED_URL}/finnhub_key")
    assert r.status_code == 200
    body = r.json()
    # P.91 review B2-06 — DELETE now delegates to the bulk-store path so both
    # share ONE side-effect chain, and therefore returns the store's restart
    # envelope alongside {ok, deleted}: clearing a broker key needs the same
    # rewire a swap does. (Pinned as a superset, not exact equality, so the
    # envelope can gain fields without a false failure here.)
    assert body["ok"] is True and body["deleted"] == "finnhub_key"
    assert body["restart_recommended"] is True
    assert "restart" in str(body["note"]).lower()

    creds = _by_name((await client.get(CRED_URL)).json())
    assert creds["finnhub_key"]["is_set"] is False
    # The delete is scoped: the other key survives.
    assert creds["alpaca_key"]["is_set"] is True
    assert fake_keyring.storage[(SERVICE_ID, "default:alpaca_key")] == "AK-KEEP-0001"

    # Unknown names are rejected with 400, not silently ignored.
    r_bad = await client.delete(f"{CRED_URL}/not_a_credential")
    assert r_bad.status_code == 400


async def test_delete_runs_the_same_post_change_hooks_as_store(client, fake_keyring):
    """P.91 review B2-06 — the Settings drawer's per-field "Clear" buttons use
    DELETE. Before the fix DELETE called `secrets.store(name, "")` directly and
    skipped every post-change hook the POST path runs, so clearing the Slack
    webhook left the RUNNING AlertSink still posting to it, and clearing the
    LIVE key left the "verified" stamp alive for the readiness gate. Pin both
    hooks on the DELETE path."""
    state = client._transport.app.state  # type: ignore[attr-defined]
    es = state.engine_state_repo
    sink = getattr(state, "alert_sink", None)

    # 1) Slack webhook: stored -> sink hot-swapped; deleted -> sink cleared AND
    #    the alert-channel verification stamp dropped (a changed channel is
    #    unverified until it is tested again).
    await client.post(
        CRED_URL,
        json={"items": [{"name": "slack_alerts_webhook",
                         "value": "https://hooks.example/T/B/XXXX"}]},
    )
    if sink is not None:
        assert sink.slack_webhook_url == "https://hooks.example/T/B/XXXX"
    await es.set("alert_channel_verified",
                 {"channel": "slack", "at": "2026-08-18T00:00:00+00:00"})

    r = await client.delete(f"{CRED_URL}/slack_alerts_webhook")
    assert r.status_code == 200
    if sink is not None:
        assert sink.slack_webhook_url is None, (
            "DELETE left the running AlertSink pointed at the cleared webhook"
        )
    assert await es.get("alert_channel_verified") is None, (
        "clearing the channel must drop its verification stamp"
    )

    # 2) LIVE-slot key: deleting it invalidates the persisted verified stamp
    #    (the readiness gate compares key_last4 against the saved key).
    await client.post(
        CRED_URL, json={"items": [{"name": "alpaca_live_key", "value": "AKLIVE-0001"}]}
    )
    await es.set("live_key_verified",
                 {"key_last4": "0001", "at": "2026-08-18T00:00:00+00:00"})
    r2 = await client.delete(f"{CRED_URL}/alpaca_live_key")
    assert r2.status_code == 200
    assert await es.get("live_key_verified") is None, (
        "clearing the LIVE key must drop the verified stamp"
    )


# ───────────────────────── keychain unavailable ─────────────────────────


async def test_post_fails_closed_when_keychain_unavailable(client, monkeypatch):
    """No working OS keychain → POST must 503 (fail closed, never write
    secrets to a black hole) while GET still answers with keychain_ok
    False so the UI can explain the problem."""
    from app.modules import secrets

    monkeypatch.setattr(secrets, "_keyring", lambda: FailingKeyring())

    r_post = await client.post(
        CRED_URL, json={"items": [{"name": "alpaca_key", "value": "AK-NEVER-9999"}]}
    )
    assert r_post.status_code == 503
    assert "keychain" in r_post.json()["detail"].lower()

    r_get = await client.get(CRED_URL)
    assert r_get.status_code == 200
    body = r_get.json()
    assert body["keychain_ok"] is False
    assert all(c["is_set"] is False for c in body["credentials"])


# ───────────────────────── CRED_NAMES / Literal drift ─────────────────────────


async def test_alert_routing_credentials_are_postable(client):
    """P.75 — the two alert-routing keys are now in CredentialIn's Literal, so
    the POST accept-list matches secrets.CRED_NAMES + the DELETE handler. Was a
    P.72-audit xfail (schema silently dropped them → 422)."""
    r = await client.post(
        CRED_URL,
        json={
            "items": [
                {
                    "name": "slack_alerts_webhook",
                    "value": "https://hooks.slack.com/services/T000/B000/XXXX",
                },
                {
                    "name": "email_alerts_to",
                    "value": "ops@example.com",
                },
            ]
        },
    )
    assert r.status_code == 200


async def test_credentialin_literal_matches_cred_names():
    """P.75 regression guard against future accept-list/schema drift: the POST
    schema Literal must exactly equal secrets.CRED_NAMES."""
    import typing

    from app.api.settings import CredentialIn
    from app.modules import secrets

    literal_names = set(typing.get_args(CredentialIn.model_fields["name"].annotation))
    assert literal_names == set(secrets.CRED_NAMES)
