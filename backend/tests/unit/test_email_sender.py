"""P.58.C — report email sender.

Verifies: OFF by default (no creds), enabled once sender+password+recipients
are present, the SMTP flow (STARTTLS → login → send) is invoked, and the
App Password is NEVER written to logs.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.modules.notifier import email_sender as es


def _cfg(**kw):
    base = dict(
        host="smtp.gmail.com", port=587, sender="contact9@example.com",
        password="app-pw-1234", recipients=["contact3@example.com", "contact10@example.com"],
    )
    base.update(kw)
    return es.EmailConfig(**base)


def test_disabled_when_missing_creds():
    assert es.EmailConfig("smtp.gmail.com", 587, "", "", []).enabled is False
    assert es.EmailConfig("smtp.gmail.com", 587, "contact11@example.com", "", ["contact12@example.com"]).enabled is False
    assert es.EmailConfig("smtp.gmail.com", 587, "", "pw", ["contact12@example.com"]).enabled is False
    assert _cfg().enabled is True


def test_load_email_config_reads_secrets_and_recipients(monkeypatch):
    monkeypatch.setattr(
        es.secrets_mod, "get",
        lambda tid, name: {"smtp_user": "contact13@example.com", "smtp_password": "pw16"}.get(name),
    )
    settings = SimpleNamespace(
        email_reports_to="contact14@example.com, contact15@example.com", smtp_host="smtp.gmail.com", smtp_port=587,
    )
    cfg = es.load_email_config(settings)  # type: ignore[arg-type]
    assert cfg.sender == "contact13@example.com"
    assert cfg.recipients == ["contact14@example.com", "contact15@example.com"]
    assert cfg.enabled is True


@pytest.mark.asyncio
async def test_send_not_configured_returns_false():
    ok, err = await es.send_report_email(
        es.EmailConfig("smtp.gmail.com", 587, "", "", []),
        subject="x", html_body="<p>x</p>",
    )
    assert ok is False
    assert err == "email_not_configured"


@pytest.mark.asyncio
async def test_send_invokes_smtp_flow(monkeypatch):
    calls = {"starttls": 0, "login": None, "sent": 0}

    class _FakeSMTP:
        def __init__(self, host, port, timeout=30):
            calls["host"] = host
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def starttls(self, context=None):
            calls["starttls"] += 1
        def login(self, user, pw):
            calls["login"] = (user, pw)
        def send_message(self, msg):
            calls["sent"] += 1
            calls["to"] = msg["To"]

    monkeypatch.setattr(es.smtplib, "SMTP", _FakeSMTP)
    ok, err = await es.send_report_email(
        _cfg(), subject="TRA daily", html_body="<p>hi</p>",
    )
    assert ok is True and err is None
    assert calls["starttls"] == 1
    assert calls["login"] == ("contact9@example.com", "app-pw-1234")
    assert calls["sent"] == 1
    assert "contact3@example.com" in calls["to"] and "contact10@example.com" in calls["to"]


@pytest.mark.asyncio
async def test_password_never_logged(monkeypatch, capsys):
    class _FakeSMTP:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def starttls(self, context=None): pass
        def login(self, *a): raise RuntimeError("auth failed")
        def send_message(self, m): pass

    monkeypatch.setattr(es.smtplib, "SMTP", _FakeSMTP)
    ok, err = await es.send_report_email(
        _cfg(password="SUPERSECRET"), subject="x", html_body="<p>x</p>",
    )
    assert ok is False
    captured = capsys.readouterr()
    assert "SUPERSECRET" not in captured.out
    assert "SUPERSECRET" not in captured.err
