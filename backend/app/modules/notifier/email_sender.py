"""P.58.C — email the end-of-day / period reports.

The operator asked for the reports to be emailed (in addition to the
local HTML files). Gmail blocks normal-password SMTP, so the operator
stores a *sending* Gmail + a Gmail **App Password** in Settings →
Credentials (keychain names `smtp_user` / `smtp_password`); the
recipients come from `settings.email_reports_to`, which ships EMPTY
(P.95 A6) and is filled in by the operator via Settings → Reports
(`POST /api/settings/email-recipients`). Email enables only once BOTH
the creds and at least one recipient exist — with no recipient,
`EmailConfig.enabled` is False and every send path skips.

The App Password is read from the OS keychain on demand and is NEVER
logged or returned in any payload.
"""
from __future__ import annotations

import asyncio
import smtplib
import ssl
from dataclasses import dataclass, field
from email.message import EmailMessage
from pathlib import Path

import structlog

from app.config import Settings
from app.modules import secrets as secrets_mod

log = structlog.get_logger("notifier.email")

DEFAULT_TENANT_ID = "default"


@dataclass(slots=True)
class EmailConfig:
    host: str
    port: int
    sender: str
    password: str  # never logged / serialized
    recipients: list[str] = field(default_factory=list)

    @property
    def enabled(self) -> bool:
        return bool(self.host and self.sender and self.password and self.recipients)


def load_email_config(
    settings: Settings | None = None,
    *,
    recipients_override: str | list[str] | None = None,
) -> EmailConfig:
    """Resolve the SMTP sender/password from the keychain + recipients.

    P.91 — `recipients_override` lets the AlertSink route CRITICAL alerts to
    the keychain-stored `email_alerts_to` address(es) instead of the report
    recipients (empty/None → the report recipients as before)."""
    settings = settings or Settings()
    try:
        sender = (secrets_mod.get(DEFAULT_TENANT_ID, "smtp_user") or "").strip()
        password = (secrets_mod.get(DEFAULT_TENANT_ID, "smtp_password") or "").strip()
    except Exception:
        sender, password = "", ""
    raw_recipients: str | list[str] | None = recipients_override
    if isinstance(raw_recipients, list):
        raw_recipients = ",".join(raw_recipients)
    if not (raw_recipients or "").strip():
        raw_recipients = settings.email_reports_to or ""
    recipients = [
        r.strip()
        for r in (raw_recipients or "").split(",")
        if r.strip()
    ]
    return EmailConfig(
        host=settings.smtp_host,
        port=int(settings.smtp_port),
        sender=sender,
        password=password,
        recipients=recipients,
    )


def _build_message(
    cfg: EmailConfig, subject: str, html_body: str, attachment_path: str | None
) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = cfg.sender
    msg["To"] = ", ".join(cfg.recipients)
    msg["Subject"] = subject
    msg.set_content(
        "Your TRA Trading report is attached as an HTML file — open it in any "
        "browser. (An HTML version is also included inline for HTML-capable "
        "mail clients.)"
    )
    msg.add_alternative(html_body, subtype="html")
    if attachment_path:
        p = Path(attachment_path)
        if p.exists():
            msg.add_attachment(
                p.read_bytes(),
                maintype="text",
                subtype="html",
                filename=p.name,
            )
    return msg


def _send_sync(
    cfg: EmailConfig, subject: str, html_body: str, attachment_path: str | None
) -> None:
    msg = _build_message(cfg, subject, html_body, attachment_path)
    context = ssl.create_default_context()
    with smtplib.SMTP(cfg.host, cfg.port, timeout=30) as server:
        server.starttls(context=context)
        server.login(cfg.sender, cfg.password)  # password never logged
        server.send_message(msg)


async def send_report_email(
    cfg: EmailConfig,
    *,
    subject: str,
    html_body: str,
    attachment_path: str | None = None,
) -> tuple[bool, str | None]:
    """Send one report email. Returns (ok, error). Best-effort: a failure
    never raises out to the caller (report file is already on disk)."""
    if not cfg.enabled:
        return False, "email_not_configured"
    try:
        await asyncio.to_thread(
            _send_sync, cfg, subject, html_body, attachment_path
        )
        log.info(
            "email.report_sent",
            recipients=len(cfg.recipients),
            subject=subject,
        )
        return True, None
    except smtplib.SMTPAuthenticationError:
        # AUDIT FIX — never return the raw SMTP server response: a
        # non-Gmail server could echo the credential in its error string.
        # Return a coarse category + log only the exception TYPE.
        log.warning("email.report_send_failed", subject=subject, reason="auth")
        return False, "smtp_auth_failed"
    except Exception as e:  # noqa: BLE001 — coarse category only, never the pw
        log.warning(
            "email.report_send_failed",
            subject=subject,
            err_type=type(e).__name__,
        )
        return False, "email_delivery_failed"
