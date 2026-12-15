"""P.100 — ntfy push alerts (the operator's chosen phone channel).

A third alert channel beside Slack and email: free, no account, open
source. The app POSTs to `<server>/<topic>`; the phone app subscribes to
that topic. It satisfies the same verified-within-7-days check that gates
arming a strategy in LIVE.

Two traps designed around, both pinned below:
  * `_dispatch` RETURNED EARLY when Slack was unconfigured, so ntfy would
    have been dead in exactly the operator's setup (no Slack webhook);
  * ntfy carries the title/tags in HTTP HEADERS, which must be ASCII — an
    em-dash in an alert title would have thrown mid-send.

And one honesty rule: the TOPIC is the secret. Anyone who learns it can
read the alerts and post convincing fakes, so it is never previewed, never
logged, and scrubbed from error bodies.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.modules.notifier.alerts import (
    Alert,
    AlertSink,
    _ascii_header,
    _ntfy_request,
)


def _alert(severity="CRITICAL", title="Kill switch engaged — NOT flat"):
    return Alert(kind="TEST", severity=severity, title=title, body="b", fields={})


# ───────────────────────── the request shape ──────────────────────────


def test_the_url_is_server_slash_topic():
    req = _ntfy_request(
        _alert(), server="https://ntfy.sh", topic="tra-abc123", token=None
    )
    assert req["url"] == "https://ntfy.sh/tra-abc123"
    # Body carries the title first, then the message (the push preview).
    assert req["data"].startswith("Kill switch engaged")
    assert req["data"].endswith("b")


def test_a_trailing_slash_on_the_server_is_tolerated():
    req = _ntfy_request(
        _alert(), server="https://ntfy.example.com/", topic="t", token=None
    )
    assert req["url"] == "https://ntfy.example.com/t"


def test_headers_are_ascii_only():
    """ntfy puts the title in an HTTP header. The app's own alert titles
    contain em-dashes, so a naive pass-through would raise mid-send."""
    req = _ntfy_request(
        _alert(title="Daily loss — FLATTEN (−5.2%)"),
        server="https://ntfy.sh",
        topic="t",
        token=None,
    )
    for k, v in req["headers"].items():
        v.encode("ascii")  # must not raise
        k.encode("ascii")
    assert "FLATTEN" in req["headers"]["Title"]


def test_the_full_text_survives_in_the_body():
    """Sanitising the header must not lose information — the body is UTF-8
    and carries the alert verbatim."""
    req = _ntfy_request(
        _alert(title="Daily loss — FLATTEN"),
        server="https://ntfy.sh",
        topic="t",
        token=None,
    )
    assert "Daily loss — FLATTEN" in req["data"]


def test_severity_drives_priority_and_tags():
    crit = _ntfy_request(_alert("CRITICAL"), server="s", topic="t", token=None)
    warn = _ntfy_request(_alert("WARN"), server="s", topic="t", token=None)
    info = _ntfy_request(_alert("INFO"), server="s", topic="t", token=None)
    assert int(crit["headers"]["Priority"]) > int(warn["headers"]["Priority"])
    assert int(warn["headers"]["Priority"]) > int(info["headers"]["Priority"])
    assert crit["headers"]["Tags"]


def test_a_token_becomes_a_bearer_header():
    req = _ntfy_request(_alert(), server="s", topic="t", token="tk_secret")
    assert req["headers"]["Authorization"] == "Bearer tk_secret"


def test_no_token_sends_no_authorization_header():
    req = _ntfy_request(_alert(), server="s", topic="t", token=None)
    assert "Authorization" not in req["headers"]


def test_ascii_header_strips_and_never_empties():
    assert _ascii_header("a — b") == "a - b"
    assert _ascii_header("") == "TRA Trading"
    assert _ascii_header("—") == "TRA Trading"


# ───────────── the dispatch trap: ntfy must not need Slack ────────────


@pytest.mark.asyncio
async def test_ntfy_fires_with_no_slack_configured():
    """THE trap. `_dispatch` used to `return` when Slack was unconfigured,
    which is exactly the operator's setup."""
    sent: list[dict] = []

    async def _ntfy(req):
        sent.append(req)

    sink = AlertSink(ntfy_topic="tra-abc", ntfy_func=_ntfy)
    await sink._dispatch(_alert())
    await sink.drain()
    assert len(sent) == 1


@pytest.mark.asyncio
async def test_slack_and_ntfy_are_independent():
    slack: list = []
    ntfy: list = []

    async def _slack(payload):
        slack.append(payload)

    async def _ntfy(req):
        ntfy.append(req)

    sink = AlertSink(
        slack_webhook_url="https://hooks.example/x",
        send_func=_slack,
        ntfy_topic="tra-abc",
        ntfy_func=_ntfy,
    )
    await sink._dispatch(_alert())
    await sink.drain()
    assert len(slack) == 1 and len(ntfy) == 1


@pytest.mark.asyncio
async def test_a_failing_ntfy_send_never_breaks_the_caller():
    async def _boom(req):
        raise RuntimeError("network down")

    sink = AlertSink(ntfy_topic="t", ntfy_func=_boom)
    await sink._dispatch(_alert())  # must not raise
    await sink.drain()


@pytest.mark.asyncio
async def test_no_topic_means_no_send():
    sent: list = []

    async def _ntfy(req):
        sent.append(req)

    sink = AlertSink(ntfy_func=_ntfy)
    await sink._dispatch(_alert())
    await sink.drain()
    assert sent == []


@pytest.mark.asyncio
async def test_non_critical_alerts_also_push():
    """Unlike email (CRITICAL only), a phone push is the channel the
    operator watches — WARN belongs there too."""
    sent: list = []

    async def _ntfy(req):
        sent.append(req)

    sink = AlertSink(ntfy_topic="t", ntfy_func=_ntfy)
    await sink._dispatch(_alert(severity="WARN"))
    await sink.drain()
    assert len(sent) == 1


@pytest.mark.asyncio
async def test_pushes_are_rate_limited_per_title():
    sent: list = []

    async def _ntfy(req):
        sent.append(req)

    sink = AlertSink(ntfy_topic="t", ntfy_func=_ntfy, ntfy_rate_limit_s=10_000.0)
    await sink._dispatch(_alert(title="same"))
    await sink._dispatch(_alert(title="same"))
    await sink._dispatch(_alert(title="different"))
    await sink.drain()
    assert len(sent) == 2


@pytest.mark.asyncio
async def test_a_failed_push_releases_its_rate_limit_slot():
    """Same invariant email has: the failure is often the outage that
    caused the alert, and burning the budget means the NEXT attempt is
    silently skipped."""
    calls: list[int] = []

    async def _flaky(req):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("down")

    sink = AlertSink(ntfy_topic="t", ntfy_func=_flaky, ntfy_rate_limit_s=10_000.0)
    await sink._dispatch(_alert(title="same"))
    await sink.drain()
    await sink._dispatch(_alert(title="same"))
    await sink.drain()
    assert len(calls) == 2


# ─────────────────── the topic is a secret ────────────────────


def test_the_topic_is_never_previewed():
    from app.modules import secrets

    assert "ntfy_topic" in secrets.NO_PREVIEW_NAMES
    assert "ntfy_token" in secrets.NO_PREVIEW_NAMES
    # The SERVER is not secret — the operator needs to see which one.
    assert "ntfy_server" not in secrets.NO_PREVIEW_NAMES


def test_the_credential_names_stay_in_lockstep():
    """A name in CRED_NAMES but not in the POST schema is silently
    unstorable (the P.72 audit xfail)."""
    from typing import get_args

    from app.api.settings import CredentialIn
    from app.modules import secrets

    literal = set(get_args(CredentialIn.model_fields["name"].annotation))
    assert literal == set(secrets.CRED_NAMES)
    for n in ("ntfy_topic", "ntfy_server", "ntfy_token"):
        assert n in literal


def test_a_no_preview_credential_reports_set_without_its_value(monkeypatch):
    from app.modules import secrets

    store: dict[str, str] = {"default:ntfy_topic": "tra-super-secret-topic"}
    monkeypatch.setattr(
        secrets, "get", lambda t, n: store.get(f"{t}:{n}", "")
    )
    rows = {s.name: s for s in secrets.list_status("default")}
    assert rows["ntfy_topic"].is_set is True
    assert rows["ntfy_topic"].preview is None
    assert "secret" not in str(rows["ntfy_topic"])


def test_the_topic_is_scrubbed_from_an_error_body():
    from app.modules.notifier.alerts import scrub_topic

    body = 'error at https://ntfy.sh/tra-abc123: bad request'
    assert "tra-abc123" not in scrub_topic(body, "tra-abc123")
    assert scrub_topic(body, None) == body


# ─────────────────── the arming gate learns ntfy ──────────────────


@pytest.mark.asyncio
async def test_alert_channel_status_knows_ntfy():
    from datetime import UTC, datetime

    from app.modules.strategies.live_enable import alert_channel_status

    class _ES:
        async def get(self, key):
            return {
                "channel": "ntfy",
                "at": datetime.now(UTC).isoformat(),
            }

    state = SimpleNamespace(
        engine_state_repo=_ES(),
        alert_sink=SimpleNamespace(ntfy_topic="t"),
        settings=SimpleNamespace(),
    )
    out = await alert_channel_status(state)
    assert out["configured"]["ntfy"] is True
    assert out["ok"] is True


@pytest.mark.asyncio
async def test_a_verified_ntfy_stamp_with_no_topic_is_not_ok(monkeypatch):
    from datetime import UTC, datetime

    from app.modules import secrets
    from app.modules.strategies.live_enable import alert_channel_status

    # P.100 review — with no topic on the sink the check falls back to the
    # keychain; a unit test must never read the operator's real one.
    monkeypatch.setattr(secrets, "get", lambda tenant, name: "")

    class _ES:
        async def get(self, key):
            return {"channel": "ntfy", "at": datetime.now(UTC).isoformat()}

    state = SimpleNamespace(
        engine_state_repo=_ES(),
        alert_sink=SimpleNamespace(ntfy_topic=None),
        settings=SimpleNamespace(),
    )
    out = await alert_channel_status(state)
    assert out["configured"]["ntfy"] is False
    assert out["ok"] is False
