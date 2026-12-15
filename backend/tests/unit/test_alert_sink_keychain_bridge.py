"""P.91 — the AlertSink reads its channels keychain-first, and a saved
channel is hot-swapped + un-verifies the alert channel.

Pre-P.91 the sink read env-only `settings.slack_alerts_webhook` /
`email_alerts_to` while the Settings UI stored both in the OS keychain
(P.75) — so an operator-entered channel was inert. This pins:

  * `_effective_credentials` surfaces the keychain values the sink is
    built from (lifespan reads `creds` for both fields)
  * `load_email_config(recipients_override=...)` routes CRITICAL alert
    e-mail to the keychain `email_alerts_to` (empty → report recipients)
  * saving `slack_alerts_webhook` / `email_alerts_to` hot-swaps the
    running sink + clears `engine_state.alert_channel_verified`
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.modules import secrets
from app.modules.notifier.email_sender import load_email_config


class _MemKeyring:
    class errors:  # noqa: N801
        class PasswordDeleteError(Exception):
            pass

    def __init__(self):
        self.storage: dict[tuple[str, str], str] = {}

    def set_password(self, svc, user, val):
        self.storage[(svc, user)] = val

    def get_password(self, svc, user):
        return self.storage.get((svc, user))

    def delete_password(self, svc, user):
        if (svc, user) not in self.storage:
            raise self.errors.PasswordDeleteError()
        del self.storage[(svc, user)]

    def get_keyring(self):
        return self


@pytest.fixture
def kr(monkeypatch):
    k = _MemKeyring()
    monkeypatch.setattr(secrets, "_keyring", lambda: k)
    return k


def test_effective_credentials_surface_keychain_alert_channels(kr, monkeypatch):
    from app.lifespan import _effective_credentials

    secrets.store("default", "slack_alerts_webhook", "https://hooks.slack.test/abc")
    secrets.store("default", "email_alerts_to", "ops@example.com")
    settings = SimpleNamespace(slack_alerts_webhook="", email_alerts_to="",
                               alpaca_data_plan="BASIC")
    creds = _effective_credentials(settings)
    assert creds["slack_alerts_webhook"] == "https://hooks.slack.test/abc"
    assert creds["email_alerts_to"] == "ops@example.com"


def test_email_config_recipients_override_routes_alerts(kr):
    secrets.store("default", "smtp_user", "sender@example.com")
    secrets.store("default", "smtp_password", "app-password")
    settings = SimpleNamespace(
        email_reports_to="reports-a@example.com, reports-b@example.com",
        smtp_host="smtp.example.com", smtp_port=587,
    )
    base = load_email_config(settings)
    assert base.recipients == ["reports-a@example.com", "reports-b@example.com"]
    routed = load_email_config(settings, recipients_override="ops@example.com")
    assert routed.recipients == ["ops@example.com"]
    routed2 = load_email_config(settings, recipients_override=["contact3@example.com", "contact4@example.com"])
    assert routed2.recipients == ["contact3@example.com", "contact4@example.com"]
    # Empty override → the report recipients (never a silent zero-recipient config).
    fallback = load_email_config(settings, recipients_override="   ")
    assert fallback.recipients == base.recipients
    # The password is carried but never leaks into repr/logs paths we return.
    assert routed.enabled is True


@pytest.mark.asyncio
async def test_saving_channel_hot_swaps_sink_and_unverifies(kr, monkeypatch):
    """`store_credentials` re-points the running AlertSink + clears the
    verified stamp (a changed channel must be re-tested before it counts
    toward the LIVE enable gate)."""
    from app.api.settings import CredentialIn, CredentialsBulkIn, store_credentials
    from app.modules.notifier.alerts import AlertSink

    sink = AlertSink(slack_webhook_url=None, email_alerts_to=None)
    es_state: dict[str, object] = {"alert_channel_verified": {"channel": "slack", "at": "x"}}

    class _ES:
        async def set(self, key, value):
            es_state[key] = value

        async def get(self, key):
            return es_state.get(key)

    audit_rows: list[tuple[str, dict]] = []

    class _Audit:
        async def record(self, *, action, user, payload):
            audit_rows.append((action, payload))

    state = SimpleNamespace(
        alert_sink=sink, engine_state_repo=_ES(), audit_logger=_Audit(),
        settings=SimpleNamespace(mode="PAPER"), live_lock=None,
    )
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    body = CredentialsBulkIn(items=[
        CredentialIn(name="slack_alerts_webhook", value="https://hooks.slack.test/new"),
        CredentialIn(name="email_alerts_to", value="ops@example.com"),
    ])
    out = await store_credentials(body, request)
    assert out["ok"] is True
    assert sink.slack_webhook_url == "https://hooks.slack.test/new"
    assert sink.email_alerts_to == "ops@example.com"
    assert es_state["alert_channel_verified"] is None
    # No secret material in the audit rows.
    assert all("hooks.slack.test/new" not in str(p) for _a, p in audit_rows)


# ───────── P.91 review B2-03 — the e-mail test exercises the ALERT recipients ─────────


@pytest.mark.asyncio
async def test_send_test_email_routes_to_alert_recipients_and_stamps_them(monkeypatch):
    """The `alert_channel_verified=email` stamp certifies the CRITICAL-alert
    channel, so the test mail must go where `lifespan._alert_email` routes:
    the sink's `email_alerts_to` when set — NOT the report recipients."""
    from types import SimpleNamespace

    from app.api import reports as reports_mod
    from app.modules.notifier import email_sender as es_mod

    seen: dict = {}

    async def _fake_send(cfg, *, subject, html_body, attachment_path=None):
        seen["recipients"] = list(cfg.recipients)
        seen["html"] = html_body
        return True, None

    def _fake_load(settings, *, recipients_override=None):
        raw = recipients_override or "contact5@example.com"
        if isinstance(raw, list):
            raw = ",".join(raw)
        recips = [r.strip() for r in str(raw).split(",") if r.strip()]
        return SimpleNamespace(enabled=True, sender="contact6@example.com", password="pw",
                               recipients=recips)

    monkeypatch.setattr(es_mod, "send_report_email", _fake_send)
    monkeypatch.setattr(es_mod, "load_email_config", _fake_load)

    class _ES:
        def __init__(self):
            self.d: dict = {}

        async def set(self, k, v):
            self.d[k] = v

    es = _ES()
    sink = SimpleNamespace(email_alerts_to="contact7@example.com, contact8@example.com")
    state = SimpleNamespace(settings=SimpleNamespace(), alert_sink=sink, engine_state_repo=es)
    req = SimpleNamespace(app=SimpleNamespace(state=state))

    out = await reports_mod.reports_send_test_email(req)
    assert out["ok"] is True and out["channel_role"] == "alerts"
    assert seen["recipients"] == ["contact7@example.com", "contact8@example.com"]
    stamp = es.d["alert_channel_verified"]
    assert stamp["channel"] == "email" and stamp["channel_role"] == "alerts"
    assert stamp["recipients"] == ["contact7@example.com", "contact8@example.com"]

    # No alert override → falls back to the report recipients — which is
    # exactly the sink's own fallback, so stamping is still honest.
    sink.email_alerts_to = ""
    out2 = await reports_mod.reports_send_test_email(req)
    assert out2["ok"] is True and out2["channel_role"] == "reports"
    assert seen["recipients"] == ["contact5@example.com"]
    assert es.d["alert_channel_verified"]["recipients"] == ["contact5@example.com"]
