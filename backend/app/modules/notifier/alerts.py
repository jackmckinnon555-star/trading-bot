"""AlertSink — Slack/email alerting for critical events.

Per pivot plan §T1.C / §P.13.2. Four documented hooks:

  - `breaker_fired`            DailyLossBreaker hits any tier
  - `kill_switch_engaged`      KillSwitch engaged (manual or automatic)
  - `reconciler_drift`         Reconciler detects DB ↔ broker divergence
  - `strategy_decay_flagged`   EdgeDecayMonitor surfaces a non-OK level

The sink is intentionally simple:

  - When `slack_webhook_url` is configured, fire-and-forget POSTs a
    Slack-formatted payload. Any error is logged but never propagates —
    alerting must NEVER break the calling code path (an alert that
    crashes the breaker is worse than no alert).
  - When no webhook is configured, every method is a no-op except for
    a structured log line so the operator can grep history.
  - Tests inject `_send_func` to capture payloads without a network call.

Email is intentionally NOT implemented in this module — Slack hits 95%
of operator workflows. Email can be added behind the same interface
later (P.G+ work).
"""
from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import structlog

log = structlog.get_logger("notifier.alerts")


# ─────────────────────────── shared types ───────────────────────────


Severity = str  # "INFO" | "WARN" | "CRITICAL"


@dataclass(slots=True)
class Alert:
    """Captured alert payload — used by tests and by the structured log."""

    kind: str        # "BREAKER_FIRED" / "KILL_ENGAGED" / "RECONCILER_DRIFT" / "STRATEGY_DECAY"
    severity: Severity
    title: str
    body: str
    fields: dict[str, Any] = field(default_factory=dict)
    ts: datetime = field(default_factory=lambda: datetime.now(UTC))


SendFunc = Callable[[dict[str, Any]], Awaitable[None]]


# ─────────────────────────── implementation ───────────────────────────


# ─────────────────────────── P.100 — ntfy push ───────────────────────────
#
# ntfy.sh is a free, account-less push service: the app POSTs to
# `<server>/<topic>`, the operator's phone app subscribes to that topic.
# The topic IS the credential — anyone who learns it can both read the
# alerts and send convincing fakes — so it is never previewed, never
# logged, and scrubbed from any error body. Mitigations the UI states
# plainly: a long random topic, an optional access token, or self-hosting.

NTFY_DEFAULT_SERVER = "https://ntfy.sh"

# ntfy carries the title/tags in HTTP HEADERS, which must be ASCII. This
# app's own alert titles contain em-dashes and minus signs, so a naive
# pass-through would raise mid-send — on the alert path, where a failure is
# silent by design.
_ASCII_FOLD = {
    "—": "-", "–": "-", "−": "-",
    "‘": "'", "’": "'", "“": '"', "”": '"',
    "…": "...", "·": "-", " ": " ",
}

_NTFY_PRIORITY = {"CRITICAL": "5", "WARN": "4", "INFO": "3"}
_NTFY_TAGS = {
    "CRITICAL": "rotating_light",
    "WARN": "warning",
    "INFO": "information_source",
}


def _ascii_header(text: str) -> str:
    """An ASCII-safe header value. Never returns empty — a blank Title
    header is worse than a generic one."""
    s = str(text or "")
    for k, v in _ASCII_FOLD.items():
        s = s.replace(k, v)
    s = s.encode("ascii", "ignore").decode("ascii").strip()
    # A title of "-" is non-empty and useless; require something readable.
    return s if any(c.isalnum() for c in s) else "TRA Trading"


def scrub_topic(text: str, topic: str | None) -> str:
    """Remove the ntfy topic from any string headed for a log."""
    if not topic:
        return text
    return str(text).replace(topic, "<ntfy-topic>")


def _ntfy_request(
    alert: "Alert", *, server: str, topic: str, token: str | None
) -> dict[str, Any]:
    """The HTTP request for one alert. Pure — the network half is separate
    so the shape is testable without mocking a client."""
    base = (server or NTFY_DEFAULT_SERVER).rstrip("/")
    headers: dict[str, str] = {
        "Title": _ascii_header(alert.title),
        "Priority": _NTFY_PRIORITY.get(alert.severity, "3"),
        "Tags": _NTFY_TAGS.get(alert.severity, "information_source"),
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    # The BODY is UTF-8, so the full text survives the header sanitising.
    lines = [alert.body or "", ""]
    if alert.title:
        lines.insert(0, str(alert.title))
        lines.insert(1, "")
    for k, v in (alert.fields or {}).items():
        if isinstance(v, (list, dict)):
            continue
        lines.append(f"{k}: {v}")
    return {
        "url": f"{base}/{topic}",
        "headers": headers,
        "data": "\n".join(x for x in lines if x is not None).strip() or "alert",
    }


class AlertSink:
    """Fan-out point for operational alerts.

    Construct once in `lifespan.py`, pass into DailyLossBreaker (existing
    `notifier` slot), KillSwitch, Reconciler, and the EdgeDecayMonitor's
    review loop.

    Tests substitute `_send_func` to capture Slack payloads without
    hitting the network.
    """

    def __init__(
        self,
        *,
        slack_webhook_url: str | None = None,
        email_alerts_to: str | None = None,
        send_func: SendFunc | None = None,
        timeout_s: float = 5.0,
        email_func: Callable[[str, str], Awaitable[bool]] | None = None,
        tray_notify: Callable[[str, str], Any] | None = None,
        email_rate_limit_s: float = 1800.0,
        ntfy_topic: str | None = None,
        ntfy_server: str | None = None,
        ntfy_token: str | None = None,
        ntfy_func: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        ntfy_rate_limit_s: float = 300.0,
    ) -> None:
        self.slack_webhook_url = (slack_webhook_url or "").strip() or None
        self.email_alerts_to = (email_alerts_to or "").strip() or None
        self.timeout_s = timeout_s
        self._send_func = send_func  # injected by tests
        self.recent: list[Alert] = []  # bounded history for /api/alerts
        # P.90 B9 — CRITICAL alerts additionally fan out to email (the
        # P.58 SMTP channel, wired by lifespan) + a tray toast. Email is
        # rate-limited per alert TITLE (default 30 min) so a repeating
        # condition can't storm the inbox; every occurrence still lands
        # in `recent` + the structured log + the tray.
        self._email_func = email_func
        self._tray_notify = tray_notify
        self._email_rate_limit_s = email_rate_limit_s
        self._last_emailed: dict[str, float] = {}
        # P.95 P1 — network sends run as BACKGROUND tasks, tracked so
        # they are not garbage-collected mid-send. Previously they were
        # awaited inline, so a hung SMTP added up to 35s to whatever
        # awaited `audit_logger.record` — including TRADE_CLOSE_FAILED
        # inside the max-hold sweep, on the very tick that drives the
        # 15:55 EOD flatten. The outage that caused the alert would
        # delay the flatten responding to it.
        self._inflight: set[asyncio.Task] = set()
        # P.100 — ntfy push. Free, no account: the app POSTs to
        # `<server>/<topic>` and the operator's phone app subscribes to that
        # topic. The TOPIC is the only secret on a public server, so it is
        # never previewed, never logged, and scrubbed from error bodies.
        self.ntfy_topic = (ntfy_topic or "").strip() or None
        self.ntfy_server = (ntfy_server or "").strip() or NTFY_DEFAULT_SERVER
        self.ntfy_token = (ntfy_token or "").strip() or None
        self._ntfy_func = ntfy_func  # injected by tests
        # Unlike email (CRITICAL only), a phone push is the channel the
        # operator actually watches, so WARN belongs there too — rate
        # limited per TITLE so a repeating condition can't storm the phone.
        self._ntfy_rate_limit_s = ntfy_rate_limit_s
        self._last_ntfy: dict[str, float] = {}

    # ─────────────────────── primary hooks ───────────────────────

    async def breaker_fired(
        self,
        *,
        tier: str,
        loss_pct: float,
        actions: list[str] | None = None,
    ) -> None:
        sev = "CRITICAL" if tier in {"FLATTEN", "KILL_24H", "KILL_7D"} else "WARN"
        await self._dispatch(
            Alert(
                kind="BREAKER_FIRED",
                severity=sev,
                title=f"Daily-loss breaker fired: {tier}",
                body=f"Loss {loss_pct:.2%} of starting equity. Actions: "
                     f"{', '.join(actions or []) or 'none'}.",
                fields={
                    "tier": tier,
                    "loss_pct": round(loss_pct, 6),
                    "actions": list(actions or []),
                },
            )
        )

    async def kill_switch_engaged(
        self, *, reason: str, manual: bool = False
    ) -> None:
        await self._dispatch(
            Alert(
                kind="KILL_ENGAGED",
                severity="CRITICAL",
                title="Kill switch engaged" + (" (manual)" if manual else ""),
                body=f"Reason: {reason}. All orders cancelled, all "
                     f"positions flattened.",
                fields={"reason": reason, "manual": manual},
            )
        )

    async def reconciler_drift(
        self,
        *,
        kind: str,                          # "DB_NOT_IN_BROKER" / "BROKER_NOT_IN_DB" / "QTY_MISMATCH"
        symbol: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        await self._dispatch(
            Alert(
                kind="RECONCILER_DRIFT",
                severity="WARN",
                title=f"Reconciler drift: {kind} on {symbol}",
                body=f"DB and broker disagree on {symbol} ({kind}). "
                     f"Investigate before next RTH.",
                fields={"kind": kind, "symbol": symbol, **(details or {})},
            )
        )

    async def strategy_decay_flagged(
        self,
        *,
        strategy_id: str,
        level: str,                         # "WATCH" | "DECAY_FLAG" | "AUTO_DISABLE"
        reasons: list[str] | None = None,
    ) -> None:
        sev = "CRITICAL" if level == "AUTO_DISABLE" else "WARN"
        await self._dispatch(
            Alert(
                kind="STRATEGY_DECAY",
                severity=sev,
                title=f"Strategy decay {level}: {strategy_id}",
                body=(
                    f"EdgeDecayMonitor flagged {strategy_id} at {level}. "
                    f"Reasons: {'; '.join(reasons or []) or 'see audit log'}."
                ),
                fields={
                    "strategy_id": strategy_id,
                    "level": level,
                    "reasons": list(reasons or []),
                },
            )
        )

    async def critical_action(
        self, action: str, payload: dict[str, Any] | None = None
    ) -> None:
        """P.90 B9 — generic entry point for the audit-logger fan-out: any
        CRITICAL audit action (failed close, re-adopted orphan, kill
        engaged, real-money lockout, emit storm, degraded reconciler)
        lands here → `recent` + log + Slack + tray toast + rate-limited
        email. Never raises."""
        fields = dict(payload or {})
        detail = "; ".join(
            f"{k}={v}" for k, v in list(fields.items())[:6]
        ) or "see the audit log"
        await self._dispatch(
            Alert(
                kind="CRITICAL_ACTION",
                severity="CRITICAL",
                title=action,
                body=detail,
                fields=fields,
            )
        )

    async def session_brief(self, *, title: str, body: str, fields: dict[str, Any] | None = None) -> str:
        """P.101 H — the pre-session checklist push. INFO severity (never the
        CRITICAL email/tray path). Never raises.

        P.101 review S1 — delivery is AWAITED here instead of spawned. The
        brief loop is its own task, and it must know whether anything arrived:
        the fire-and-forget send always "succeeded", so a push with no channel,
        or one ntfy refused, was recorded as sent and never retried. Returns
          * "delivered"   — at least one channel accepted it;
          * "no_channel"  — no ntfy topic or Slack webhook is configured;
          * "failed"      — the server refused or could not be reached, so
                            nothing arrived and a retry cannot duplicate it;
          * "unconfirmed" — timed out or broke mid-send; it may have arrived,
                            so it is not retried.
        The alert is always kept in `recent` (the in-app alert list)."""
        safe_title = title.encode("ascii", "ignore").decode("ascii") or "TRA session brief"
        alert = Alert(kind="SESSION_BRIEF", severity="INFO", title=safe_title, body=body,
                      fields=dict(fields or {}))
        self._log_alert(alert)
        self.recent.append(alert)
        if len(self.recent) > 50:
            self.recent = self.recent[-50:]
        outcomes: list[str] = []
        if self.ntfy_topic:
            req = _ntfy_request(alert, server=self.ntfy_server, topic=self.ntfy_topic, token=self.ntfy_token)
            outcomes.append(await self._deliver_once(self._ntfy_func or self._send_via_ntfy, req, channel="ntfy"))
        if self.slack_webhook_url or self._send_func is not None:
            send = self._send_func or (lambda p: self._send_via_slack(p, strict=True))
            outcomes.append(await self._deliver_once(send, _format_slack(alert), channel="slack"))
        if not outcomes:
            return "no_channel"
        for o in ("delivered", "unconfirmed", "failed"):
            if o in outcomes:
                return o
        return "failed"

    async def _deliver_once(self, send, payload: Any, *, channel: str) -> str:
        try:
            # A little longer than the HTTP client's own timeout, so a stalled
            # CONNECT surfaces as httpx's ConnectTimeout (nothing sent → safe
            # to retry) rather than as this wait's ambiguous timeout.
            await asyncio.wait_for(send(payload), timeout=self.timeout_s + 2.0)
            return "delivered"
        except TimeoutError:
            log.warning("alert.brief_send_timeout", channel=channel)
            return "unconfirmed"
        except Exception as e:  # noqa: BLE001
            msg = scrub_topic(str(e), self.ntfy_topic)
            # Classify on the raw text: our own "ntfy HTTP <code>" carries only
            # the status code, and scrubbing a short topic could mangle it.
            refused = (isinstance(e, RuntimeError) and str(e).startswith(("ntfy HTTP", "slack HTTP"))) or \
                type(e).__name__ in {"ConnectError", "ConnectTimeout"}
            log.warning("alert.brief_send_err", channel=channel, err=msg, refused=refused)
            return "failed" if refused else "unconfirmed"

    # ─────────────────────── DailyLossBreaker adapter ───────────────────────

    async def as_breaker_notifier(self, severity: Severity, message: str) -> None:
        """Adapter compatible with `DailyLossBreaker(notifier=callable)`.

        DailyLossBreaker calls `notifier("CRITICAL", "DAILY LOSS FLATTEN — …")`;
        we route those into Slack via the breaker_fired channel inferred from
        the message.
        """
        # Try to extract tier from the breaker's message format
        # ("DAILY LOSS WARN", "DAILY LOSS PAUSE", "DAILY LOSS FLATTEN", etc.)
        tier = "UNKNOWN"
        for marker in ("WARN", "PAUSE", "FLATTEN", "KILL 24H", "KILL 7D"):
            if marker in message:
                tier = marker.replace(" ", "_")
                break
        await self._dispatch(
            Alert(
                kind="BREAKER_FIRED",
                severity=severity,
                title=f"Breaker: {tier}",
                body=message,
                fields={"tier": tier},
            )
        )

    # ─────────────────────── plumbing ───────────────────────

    # Keys that `_dispatch` passes to structlog itself. A payload field
    # with one of these names would arrive as a DUPLICATE keyword and
    # raise TypeError — see `_log_alert`.
    _RESERVED_LOG_KEYS = ("severity", "title", "event")

    def _log_alert(self, alert: Alert) -> None:
        """Structured log line for an alert — the audit trail when no
        Slack webhook is configured.

        P.95 review (CRITICAL, reproduced): this used to splat
        `**alert.fields` straight into `log.info(..., severity=...,
        title=...)`. Any payload carrying its OWN `severity` / `title`
        key therefore passed that keyword TWICE and raised
        `TypeError: got multiple values for keyword argument 'severity'`
        — before `recent.append`, before the tray toast, before the
        email. Wiring-gap payloads carry exactly such a key, so EVERY
        `WIRING_GAP_CRITICAL` notification was silently swallowed and
        surfaced only as a generic `audit.alert_hook_err` warning. That
        killed the off-dashboard alert for the one control built to
        detect a dead trading loop.

        Two independent guards now: colliding keys are namespaced rather
        than dropped (no information lost), and the whole log step is
        wrapped so a future collision can never again take the
        notification path down with it. The log is the LEAST important
        step here — the tray toast and the email are the point.
        """
        try:
            safe = {
                (f"field_{k}" if k in self._RESERVED_LOG_KEYS else k): v
                for k, v in (alert.fields or {}).items()
            }
            log.info(
                f"alert.{alert.kind.lower()}",
                severity=alert.severity,
                title=alert.title,
                **safe,
            )
        except Exception as e:  # noqa: BLE001 — logging must never mute an alert
            log.warning("alert.log_err", kind=alert.kind, err=str(e))

    async def _dispatch(self, alert: Alert) -> None:
        self._log_alert(alert)

        # Bounded in-memory history (most recent 50 alerts) so /api/alerts
        # has data to render in the dashboard.
        self.recent.append(alert)
        if len(self.recent) > 50:
            self.recent = self.recent[-50:]

        # P.90 B9 — CRITICAL alerts additionally reach the operator OFF
        # the dashboard: a tray toast (every occurrence) + an email
        # (rate-limited per title). Both best-effort — alerting must
        # never break the calling code path.
        if alert.severity == "CRITICAL":
            # The tray toast is synchronous and local — no reason to defer.
            if self._tray_notify is not None:
                try:
                    self._tray_notify(alert.title, alert.body)
                except Exception as e:
                    log.warning("alert.tray_err", err=str(e))
            if self._email_func is not None:
                import time as _time

                now_mono = _time.monotonic()
                last = self._last_emailed.get(alert.title)
                if last is None or (now_mono - last) >= self._email_rate_limit_s:
                    # RESERVE the per-title slot synchronously.
                    #
                    # Moving the send to a background task (P.95 P1) broke
                    # the rate limit on its own: the check read a stamp the
                    # task had not written yet, so N rapid duplicates all
                    # passed and all sent — precisely the inbox storm the
                    # limit exists to prevent. Reserving here closes that
                    # race; `_email_once` rolls the reservation back if the
                    # send visibly fails, which preserves the P.90 review
                    # invariant that a failed send must NOT consume the
                    # 30-minute budget.
                    self._last_emailed[alert.title] = now_mono
                    self._spawn(self._email_once(alert, now_mono, prev=last))

        # P.100 — ntfy push. Placed BEFORE the Slack branch and spawned
        # independently: the old code `return`ed here when Slack was
        # unconfigured, which would have made ntfy dead in exactly the
        # operator's setup (no Slack webhook, phone push as the channel).
        if self.ntfy_topic and (self._ntfy_func is not None or True):
            import time as _time

            now_mono = _time.monotonic()
            last = self._last_ntfy.get(alert.title)
            if last is None or (now_mono - last) >= self._ntfy_rate_limit_s:
                # Reserve the slot synchronously (same race the email path
                # hit when its send moved to a background task); the send
                # rolls it back if it visibly fails.
                self._last_ntfy[alert.title] = now_mono
                self._spawn(self._ntfy_once(alert, now_mono, prev=last))

        # Network send is best-effort and non-blocking on failure.
        if not self.slack_webhook_url and self._send_func is None:
            return  # no sink; the structured log above is the audit trail
        self._spawn(self._slack_once(alert))

    # ─────────────── P.95 P1 — background send plumbing ───────────────

    def _spawn(self, coro) -> None:
        """Run a send in the background, tracked so it cannot be GC'd."""
        try:
            task = asyncio.ensure_future(coro)
        except RuntimeError:  # no running loop (sync context) — drop safely
            coro.close()
            log.debug("alert.no_event_loop")
            return
        self._inflight.add(task)
        task.add_done_callback(self._inflight.discard)

    async def _email_once(
        self, alert: Alert, now_mono: float, *, prev: float | None = None
    ) -> None:
        """Send, and RELEASE the reserved rate-limit slot if it failed.

        P.90 review invariant, preserved through the P.95 move to a
        background task: a FAILED send must not consume the 30-minute
        budget. That failure is often the same network outage that caused
        the critical event, and burning the budget meant the next episode's
        single attempt was silently skipped and ZERO off-machine
        notifications were delivered.
        """
        try:
            ok = await asyncio.wait_for(
                self._email_func(  # type: ignore[misc]
                    f"TRA Trading ALERT: {alert.title}",
                    f"<p><b>{alert.title}</b></p><p>{alert.body}</p>",
                ),
                timeout=30.0,
            )
            if ok is False:
                self._release_email_slot(alert.title, now_mono, prev)
        except Exception as e:  # noqa: BLE001
            log.warning("alert.email_err", err=str(e))
            self._release_email_slot(alert.title, now_mono, prev)

    def _release_email_slot(
        self, title: str, reserved: float, prev: float | None
    ) -> None:
        """Undo OUR reservation only — never clobber a newer send's stamp."""
        if self._last_emailed.get(title) != reserved:
            return
        if prev is None:
            self._last_emailed.pop(title, None)
        else:
            self._last_emailed[title] = prev

    async def _ntfy_once(
        self, alert: Alert, now_mono: float, *, prev: float | None = None
    ) -> None:
        """Push one alert, releasing the reserved rate-limit slot when the
        send visibly fails (the same invariant the email path holds: the
        failure is often the outage that CAUSED the alert, and burning the
        budget silently skips the next attempt)."""
        req = _ntfy_request(
            alert,
            server=self.ntfy_server,
            topic=self.ntfy_topic or "",
            token=self.ntfy_token,
        )
        send = self._ntfy_func or self._send_via_ntfy
        try:
            await asyncio.wait_for(send(req), timeout=self.timeout_s)
        except TimeoutError:
            log.warning("alert.ntfy_timeout", kind=alert.kind)
            self._release_ntfy_slot(alert.title, now_mono, prev)
        except Exception as e:  # noqa: BLE001
            log.warning(
                "alert.ntfy_err",
                kind=alert.kind,
                err=scrub_topic(str(e), self.ntfy_topic),
            )
            self._release_ntfy_slot(alert.title, now_mono, prev)

    def _release_ntfy_slot(
        self, title: str, reserved: float, prev: float | None
    ) -> None:
        """Undo OUR reservation only — never clobber a newer send's stamp."""
        if self._last_ntfy.get(title) != reserved:
            return
        if prev is None:
            self._last_ntfy.pop(title, None)
        else:
            self._last_ntfy[title] = prev

    async def _send_via_ntfy(self, req: dict[str, Any]) -> None:
        try:
            import httpx
        except ImportError:
            log.error("alert.httpx_missing")
            return
        async with httpx.AsyncClient(timeout=self.timeout_s) as client:
            r = await client.post(
                req["url"],
                content=req["data"].encode("utf-8"),
                headers=req["headers"],
            )
            if r.status_code >= 400:
                log.warning(
                    "alert.ntfy_non_2xx",
                    status=r.status_code,
                    # NEVER echo the URL: it contains the topic.
                    body=scrub_topic(r.text[:200], self.ntfy_topic),
                )
                # P.100 review C09 — a 429/5xx is a FAILED send, not a
                # delivered one. Returning normally left the per-title slot
                # reserved, so a rate-limited KILL_SWITCH_INCOMPLETE push
                # silenced every repeat for five minutes. Raising lets
                # `_ntfy_once` release the slot. The message carries only the
                # status code — `_ntfy_once` logs str(e), and the URL and body
                # can both contain the topic.
                raise RuntimeError(f"ntfy HTTP {r.status_code}")

    async def _slack_once(self, alert: Alert) -> None:
        send = self._send_func or self._send_via_slack
        try:
            await asyncio.wait_for(send(_format_slack(alert)), timeout=self.timeout_s)
        except TimeoutError:
            log.warning("alert.send_timeout", kind=alert.kind)
        except Exception as e:  # noqa: BLE001
            log.warning("alert.send_err", kind=alert.kind, err=str(e))

    def inflight_count(self) -> int:
        return len(self._inflight)

    async def drain(self, *, timeout: float = 10.0) -> None:
        """Await outstanding sends — used at shutdown and in tests so a
        send in flight is not lost when the loop closes."""
        pending = [t for t in self._inflight if not t.done()]
        if not pending:
            return
        with contextlib.suppress(Exception):
            await asyncio.wait(pending, timeout=timeout)

    async def _send_via_slack(self, payload: dict[str, Any], *, strict: bool = False) -> None:
        url = self.slack_webhook_url
        if not url:
            return
        # Use httpx in async mode. Imported lazily so unit tests that
        # never reach this branch don't need network mocks.
        try:
            import httpx
        except ImportError:
            log.error("alert.httpx_missing")
            return
        async with httpx.AsyncClient(timeout=self.timeout_s) as client:
            r = await client.post(url, json=payload)
            if r.status_code >= 400:
                log.warning(
                    "alert.slack_non_2xx",
                    status=r.status_code,
                    body=r.text[:200],
                )
                if strict:
                    raise RuntimeError(f"slack HTTP {r.status_code}")


# ─────────────────────────── Slack payload formatter ───────────────────────────


_SEVERITY_COLOR = {
    "CRITICAL": "#ff4d4d",
    "WARN":     "#e7a721",
    "INFO":     "#4a9eff",
}


def _format_slack(alert: Alert) -> dict[str, Any]:
    """Slack incoming-webhook payload using the legacy `attachments` shape
    so a single hook works with both Slack and Mattermost / Discord
    Slack-compatible endpoints.
    """
    color = _SEVERITY_COLOR.get(alert.severity, "#888888")
    fields = [
        {"title": k, "value": str(v), "short": True}
        for k, v in alert.fields.items()
        if k not in {"actions"} and not isinstance(v, (list, dict))
    ]
    if alert.fields.get("actions"):
        fields.append({
            "title": "actions",
            "value": ", ".join(alert.fields["actions"]),
            "short": False,
        })
    return {
        "text": f"[{alert.severity}] {alert.title}",
        "attachments": [
            {
                "color": color,
                "title": alert.title,
                "text": alert.body,
                "fields": fields,
                "ts": int(alert.ts.timestamp()),
                "footer": f"TRA Trading · {alert.kind}",
            }
        ],
    }
