"""P.95 review (CRITICAL) — an alert payload must never mute its own alert.

`AlertSink._dispatch` splatted `**alert.fields` into a structlog call that
already passed `severity=` and `title=` explicitly. Any payload carrying
its OWN `severity` or `title` key therefore supplied that keyword twice
and raised `TypeError: got multiple values for keyword argument
'severity'` — BEFORE `recent.append`, before the tray toast, before the
email.

Wiring-gap payloads carry exactly such a key (`wiring_check` audits
`payload={**gap, "source": ...}` and every gap dict has `severity`, and
since P.95 also `kind`). So EVERY `WIRING_GAP_CRITICAL` notification was
silently swallowed — the off-dashboard alert for the one control built to
detect a dead trading loop reached nobody. The audit row survived (the
hook is suppressed inside `audit_logger.record`), which is precisely why
it was invisible: it surfaced only as a generic `audit.alert_hook_err`.
"""
from __future__ import annotations

import pytest

from app.modules.notifier.alerts import AlertSink


def _sink(sent: list, toasts: list | None = None) -> AlertSink:
    async def _email(subject: str, _html: str) -> bool:
        sent.append(subject)
        return True

    return AlertSink(
        email_func=_email,
        tray_notify=(lambda t, b: toasts.append(t)) if toasts is not None else None,
    )


# The exact payload `wiring_check.run_wiring_check` sends for a red gap.
_WIRING_GAP_PAYLOAD = {
    "key": "engine_tick_fresh",
    "label": "engine tick fresh",
    "severity": "red",       # collides with the explicit severity= kwarg
    "kind": "runtime",
    "reason": "the trading loop has not completed a tick for 63000s",
    "source": "ops_loop",
}


@pytest.mark.asyncio
async def test_wiring_gap_critical_actually_delivers():
    """THE regression: this raised TypeError and delivered nothing."""
    sent: list = []
    toasts: list = []
    sink = _sink(sent, toasts)

    await sink.critical_action("WIRING_GAP_CRITICAL", _WIRING_GAP_PAYLOAD)
    await sink.drain(timeout=3.0)

    assert len(sink.recent) == 1, "alert never reached /api/alerts history"
    assert toasts == ["WIRING_GAP_CRITICAL"], "tray toast was swallowed"
    assert sent == ["TRA Trading ALERT: WIRING_GAP_CRITICAL"], "email swallowed"


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_key", ["severity", "title", "event"])
async def test_no_reserved_payload_key_can_mute_an_alert(bad_key: str):
    """Every key `_dispatch` passes to structlog itself must be safe to
    receive in a payload."""
    sent: list = []
    sink = _sink(sent)

    await sink.critical_action("KILL_SWITCH_ENGAGED", {bad_key: "x", "a": 1})
    await sink.drain(timeout=3.0)

    assert len(sink.recent) == 1, f"payload key {bad_key!r} muted the alert"
    assert sent, f"payload key {bad_key!r} muted the email"


@pytest.mark.asyncio
async def test_colliding_fields_are_namespaced_not_dropped():
    """Information is preserved — a colliding key is renamed, not lost."""
    sink = _sink([])
    await sink.critical_action("WIRING_GAP_CRITICAL", _WIRING_GAP_PAYLOAD)
    await sink.drain(timeout=3.0)

    alert = sink.recent[0]
    # The Alert itself keeps the payload verbatim; only the LOG line
    # namespaces the colliding keys.
    assert alert.fields["severity"] == "red"
    assert alert.fields["key"] == "engine_tick_fresh"
    assert alert.severity == "CRITICAL"  # the alert's own severity is unchanged


@pytest.mark.asyncio
async def test_a_logging_failure_can_never_mute_the_notification(monkeypatch):
    """Defense in depth: even if the log step blows up for some future
    reason, the tray toast and the email still go out."""
    import app.modules.notifier.alerts as alerts_mod

    def _boom(*_a, **_kw):
        raise RuntimeError("structlog exploded")

    monkeypatch.setattr(alerts_mod.log, "info", _boom)

    sent: list = []
    toasts: list = []
    sink = _sink(sent, toasts)
    await sink.critical_action("KILL_SWITCH_ENGAGED", {"reason": "test"})
    await sink.drain(timeout=3.0)

    assert len(sink.recent) == 1
    assert toasts and sent, "a logging failure took the alert path down"
