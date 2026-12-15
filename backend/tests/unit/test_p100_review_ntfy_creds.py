"""P.100 review C09 / C10 — ntfy push delivery and credential redaction.

  * C09 — an HTTP error from ntfy (429 per-visitor rate limit, a 5xx) was
    treated as a delivered push, so the per-title rate-limit slot stayed
    reserved and every repeat of that alert was skipped for five minutes.
  * C10 — the CREDENTIAL_CHANGED audit row stored the last four characters
    of the ntfy topic and token, which the credential listing deliberately
    never previews (the topic IS the credential).
"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.api.settings import store_credentials
from app.modules.notifier.alerts import Alert, AlertSink
from tests.unit.test_settings_api_credentials import (  # noqa: F401 — fixture
    FakeAudit,
    _bulk,
    _request,
    fake_keyring,
)

# drives the real ntfy sender against a fake httpx client (tests/conftest.py)
USES_REAL_ALERT_SENDERS = True


def _alert(title="KILL_SWITCH_INCOMPLETE") -> Alert:
    return Alert(
        kind="audit",
        severity="CRITICAL",
        title=title,
        body="flatten finished unverified",
        ts=datetime.now(UTC),
        fields={},
    )


class _Resp:
    def __init__(self, status: int, text: str = "") -> None:
        self.status_code = status
        self.text = text


def _fake_httpx(monkeypatch, statuses: list[int], calls: list[int]) -> None:
    import httpx

    class _Client:
        def __init__(self, *a, **k) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, content=None, headers=None):
            calls.append(1)
            status = statuses[min(len(calls), len(statuses)) - 1]
            return _Resp(status, f"rate limited at {url}")

    monkeypatch.setattr(httpx, "AsyncClient", _Client)


# ───────────────────────── C09 ─────────────────────────


@pytest.mark.asyncio
async def test_a_429_from_ntfy_releases_the_rate_limit_slot(monkeypatch):
    calls: list[int] = []
    _fake_httpx(monkeypatch, [429, 200], calls)
    sink = AlertSink(ntfy_topic="tra-topic-abc", ntfy_rate_limit_s=10_000.0)
    await sink._dispatch(_alert())
    await sink.drain()
    assert "KILL_SWITCH_INCOMPLETE" not in sink._last_ntfy
    # the very next repeat is attempted instead of silently skipped
    await sink._dispatch(_alert())
    await sink.drain()
    assert len(calls) == 2
    assert "KILL_SWITCH_INCOMPLETE" in sink._last_ntfy


@pytest.mark.asyncio
async def test_a_delivered_push_still_consumes_its_slot(monkeypatch):
    calls: list[int] = []
    _fake_httpx(monkeypatch, [200], calls)
    sink = AlertSink(ntfy_topic="tra-topic-abc", ntfy_rate_limit_s=10_000.0)
    await sink._dispatch(_alert())
    await sink._dispatch(_alert())
    await sink.drain()
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_the_failure_log_never_carries_the_topic(monkeypatch):
    calls: list[int] = []
    _fake_httpx(monkeypatch, [503], calls)
    seen: list[str] = []
    from app.modules.notifier import alerts

    real = alerts.log.warning

    def _capture(event, **kw):
        seen.append(json.dumps({"event": event, **{k: str(v) for k, v in kw.items()}}))
        return real(event, **kw)

    monkeypatch.setattr(alerts.log, "warning", _capture)
    sink = AlertSink(ntfy_topic="tra-topic-abc", ntfy_rate_limit_s=10_000.0)
    await sink._dispatch(_alert())
    await sink.drain()
    assert any("ntfy_err" in s for s in seen)
    assert all("tra-topic-abc" not in s for s in seen)


# ───────────────────────── C10 ─────────────────────────


@pytest.mark.asyncio
async def test_the_ntfy_topic_and_token_are_never_previewed_in_the_audit(fake_keyring):  # noqa: F811
    audit = FakeAudit()
    topic = "tra-7f3c9a12e0b4d5e6"
    token = "tk_privateserver_ZQ91"
    await store_credentials(
        _bulk(ntfy_topic=topic, ntfy_token=token, ntfy_server="https://ntfy.sh"),
        _request(audit=audit),
    )
    by_key = {p["key"]: p for a, p in audit.rows if a == "CREDENTIAL_CHANGED"}
    assert by_key["ntfy_topic"]["redacted_value"] == "(set)"
    assert by_key["ntfy_token"]["redacted_value"] == "(set)"
    # the server is not secret — the operator needs to see which one
    assert by_key["ntfy_server"]["redacted_value"] == "https://ntfy.sh"
    dumped = json.dumps([p for _, p in audit.rows])
    for secret in (topic, token):
        assert secret not in dumped
        assert secret[-4:] not in dumped


@pytest.mark.asyncio
async def test_a_short_secret_is_never_logged_in_full(fake_keyring):  # noqa: F811
    audit = FakeAudit()
    await store_credentials(_bulk(flexis_key="abc"), _request(audit=audit))
    payload = next(p for a, p in audit.rows if a == "CREDENTIAL_CHANGED")
    assert payload["redacted_value"] == "(set)"


def test_the_audit_uses_the_same_classification_as_the_listing():
    import inspect

    from app.api import settings

    src = inspect.getsource(settings.store_credentials)
    assert "NO_PREVIEW_NAMES" in src and "NON_SECRET_NAMES" in src
    _ = SimpleNamespace
