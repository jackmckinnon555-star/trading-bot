"""P.95 A6 — the shipped defaults must not name a stranger's inbox.

`Settings.email_reports_to` shipped with two hardcoded personal addresses
(`contact21@example.com,contact22@example.com`). That value is
not just the report recipient list: `lifespan._alert_email` passes
`recipients_override=<sink.email_alerts_to>` to `load_email_config`, and
that helper falls back to `settings.email_reports_to` whenever the
override is empty — which it is until the operator fills in Settings →
Alerts. So a second operator who followed the documented SMTP setup path
(store `smtp_user` + `smtp_password`, nothing else) would silently mail a
stranger BOTH their end-of-day reports AND their kill-switch /
daily-loss-breaker CRITICAL alerts, with no consent step and no UI naming
the recipients.

These tests pin the CLASS of defect, not just the two addresses:

  * the shipped default is empty
  * `app/config.py` carries no personal-mailbox literal in live code
  * with no recipients configured, the report send is SKIPPED (it does
    not fall back to anything)
  * the AlertSink has no fallback recipient by default

The operator's own write path (`POST /api/settings/email-recipients` ->
`engine_state` -> boot replay) is unaffected and is covered here too, so
"empty default" can never be mistaken for "recipients cannot be set".
"""
from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

import app.config as config_mod
import app.modules.notifier.email_sender as email_sender
from app.api.settings import parse_email_recipients
from app.config import Settings
from app.modules.notifier.alerts import AlertSink
from app.modules.notifier.email_sender import load_email_config

CONFIG_PY = Path(config_mod.__file__)

#: Free-mail / personal-mailbox shapes that must never be a shipped default.
_PERSONAL_MAIL_RE = re.compile(r"@gmail\.com|@outlook\.|@yahoo\.", re.IGNORECASE)


def _fake_smtp_creds(monkeypatch, user="sender@example.com", pw="app-password"):
    """Pretend the operator stored a sending Gmail + App Password.

    Without this the config is disabled for a *credential* reason and the
    recipient assertions would prove nothing."""
    store = {"smtp_user": user, "smtp_password": pw}
    monkeypatch.setattr(
        email_sender.secrets_mod,
        "get",
        lambda tenant, name: store.get(name, ""),
    )


def _settings_stub(recipients: str):
    return SimpleNamespace(
        email_reports_to=recipients,
        smtp_host="smtp.gmail.com",
        smtp_port=587,
    )


# ───────────────────────── the shipped default ─────────────────────────


def test_no_report_recipients_shipped_by_default(monkeypatch):
    """The binary ships with NO recipient. Anything else mails a stranger."""
    for var in ("EMAIL_REPORTS_TO", "TRA_EMAIL_REPORTS_TO"):
        monkeypatch.delenv(var, raising=False)
    assert Settings(_env_file=None).email_reports_to == ""
    # Pin the declared default too, so an env-var side effect can never
    # make this test pass for the wrong reason.
    assert Settings.model_fields["email_reports_to"].default == ""


def test_config_source_has_no_personal_mailbox_literal():
    """Pins the CLASS: no personal address anywhere in live config code.

    Comments are exempt (an explanatory address in prose is not shipped
    behaviour); everything the interpreter executes is not."""
    offenders: list[str] = []
    for lineno, raw in enumerate(
        CONFIG_PY.read_text(encoding="utf-8").splitlines(), start=1
    ):
        code = raw.split("#", 1)[0]
        if _PERSONAL_MAIL_RE.search(code):
            offenders.append(f"{CONFIG_PY.name}:{lineno}: {raw.strip()}")
    assert not offenders, (
        "A personal mailbox is hardcoded in shipped config code. This value "
        "becomes the default report recipient AND the AlertSink's fallback "
        "destination for CRITICAL alerts, so every other operator's reports "
        "and kill-switch alerts would go to this stranger:\n  "
        + "\n  ".join(offenders)
    )


# ───────────────────── degrades cleanly when empty ─────────────────────


def test_parse_email_recipients_empty_is_empty_list():
    assert parse_email_recipients("") == []
    assert parse_email_recipients(None) == []


def test_report_email_disabled_when_no_recipients(monkeypatch):
    """Full SMTP creds + zero recipients => disabled, not "send anyway"."""
    _fake_smtp_creds(monkeypatch)
    cfg = load_email_config(_settings_stub(Settings(_env_file=None).email_reports_to))
    assert cfg.recipients == []
    assert cfg.enabled is False
    # ...and the sender itself refuses rather than raising.
    assert cfg.sender and cfg.password  # creds ARE present; recipients are not


async def test_send_report_email_refuses_without_recipients(monkeypatch):
    _fake_smtp_creds(monkeypatch)
    cfg = load_email_config(_settings_stub(""))
    sent: list[object] = []
    monkeypatch.setattr(
        email_sender, "_send_sync", lambda *a, **k: sent.append(a)
    )
    ok, err = await email_sender.send_report_email(
        cfg, subject="x", html_body="<p>x</p>"
    )
    assert (ok, err) == (False, "email_not_configured")
    assert sent == [], "SMTP was contacted with no recipients configured"


async def test_scheduled_report_send_is_skipped_without_recipients(
    monkeypatch, tmp_path
):
    """The automatic end-of-day path bails out before building a message."""
    from app.modules.reports import scheduler_runner

    _fake_smtp_creds(monkeypatch)
    calls: list[tuple] = []

    async def _boom(*a, **k):  # pragma: no cover - must never run
        calls.append((a, k))
        return True, None

    monkeypatch.setattr(email_sender, "send_report_email", _boom)

    out = tmp_path / "report.html"
    out.write_text("<html>report</html>", encoding="utf-8")
    deps = SimpleNamespace(
        settings=_settings_stub(""),
        audit_logger=None,
        engine_state_repo=None,
    )
    await scheduler_runner._maybe_email(
        deps, SimpleNamespace(cadence="DAILY", period_label="2026-08-26"), out
    )
    assert calls == [], "a report was emailed with no configured recipient"


async def test_test_email_endpoint_reports_missing_recipients(monkeypatch):
    """`/api/reports/send-test-email` names the gap instead of sending."""
    from app.api import reports as reports_api

    _fake_smtp_creds(monkeypatch)
    request = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(settings=_settings_stub(""), alert_sink=None)
        )
    )
    res = await reports_api.reports_send_test_email(request)  # type: ignore[arg-type]
    assert res["ok"] is False
    assert res["error"] == "email_not_configured"
    assert "email_reports_to" in res["missing"]
    assert res["recipients"] == []


# ───────────────────────── the alert fallback ──────────────────────────


def test_alert_sink_has_no_fallback_recipient_by_default(monkeypatch):
    """CRITICAL alerts must reach nobody rather than reach a stranger.

    Mirrors `lifespan._alert_email`: no keychain `email_alerts_to` =>
    `recipients_override` is None => `load_email_config` falls through to
    `settings.email_reports_to`."""
    _fake_smtp_creds(monkeypatch)
    sink = AlertSink()
    assert sink.email_alerts_to is None

    override = getattr(sink, "email_alerts_to", None)
    ecfg = load_email_config(
        _settings_stub(Settings(_env_file=None).email_reports_to),
        recipients_override=override,
    )
    assert ecfg.recipients == [], (
        "With no alert address configured the AlertSink falls back to the "
        "report recipients — a shipped default there is the CRITICAL-alert "
        f"destination for every operator: {ecfg.recipients}"
    )
    assert ecfg.enabled is False


# ─────────────── the operator can still set recipients ─────────────────


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("me@example.com", ["me@example.com"]),
        (" contact23@example.com , contact24@example.com ", ["contact23@example.com", "contact24@example.com"]),
        (["contact23@example.com", "contact23@example.com"], ["contact23@example.com"]),
    ],
)
def test_operator_can_still_configure_recipients(raw, expected):
    assert parse_email_recipients(raw) == expected


async def test_boot_replay_restores_operator_recipients():
    """Empty default + persisted list => the operator's list wins at boot."""
    from app.api.settings import apply_persisted_email_recipients

    class _Repo:
        async def get(self, key):
            return "operator@example.com" if key == "email_reports_to" else None

    settings = _settings_stub("")
    recips = await apply_persisted_email_recipients(settings, _Repo())
    assert recips == ["operator@example.com"]
    assert settings.email_reports_to == "operator@example.com"


async def test_boot_replay_with_nothing_persisted_stays_empty():
    from app.api.settings import apply_persisted_email_recipients

    class _Repo:
        async def get(self, key):
            return None

    assert await apply_persisted_email_recipients(_settings_stub(""), _Repo()) == []
