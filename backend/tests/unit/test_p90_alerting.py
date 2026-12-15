"""P.90 B9 — alerting actually leaves the machine.

Pins:
  * `AlertSink.critical_action` lands in `recent` (the /api/alerts source),
    fires the tray toast on every CRITICAL, and emails with a per-title
    rate limit; sink failures never propagate.
  * `AuditLogger.alert_hook` — the audit log is the single choke point, so
    every recorded critical action reaches the fan-out; a broken hook can
    never break (or un-persist) the audit trail.
  * The reconciler emits RECONCILER_DEGRADED once per episode after 10
    consecutive failed broker reads (~5 min of fills not syncing).
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.modules.notifier.alerts import AlertSink


class _Spy:
    def __init__(self):
        self.emails: list[str] = []
        self.toasts: list[str] = []

    async def email(self, subject: str, body: str) -> bool:
        self.emails.append(subject)
        return True

    def tray(self, title: str, message: str) -> None:
        self.toasts.append(title)


# ── AlertSink.critical_action ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_critical_action_lands_in_recent_and_fans_out():
    spy = _Spy()
    sink = AlertSink(email_func=spy.email, tray_notify=spy.tray)
    await sink.critical_action(
        "TRADE_CLOSE_FAILED", {"trade_id": 42, "symbol": "QQQ"}
    )
    await sink.drain()
    assert sink.recent and sink.recent[-1].kind == "CRITICAL_ACTION"
    assert sink.recent[-1].title == "TRADE_CLOSE_FAILED"
    assert sink.recent[-1].severity == "CRITICAL"
    assert spy.toasts == ["TRADE_CLOSE_FAILED"]
    assert len(spy.emails) == 1


@pytest.mark.asyncio
async def test_email_rate_limited_per_title_but_tray_always_fires():
    spy = _Spy()
    sink = AlertSink(email_func=spy.email, tray_notify=spy.tray)
    await sink.critical_action("TRADE_CLOSE_FAILED", {})
    await sink.critical_action("TRADE_CLOSE_FAILED", {})
    await sink.critical_action("RECONCILER_DEGRADED", {})
    await sink.drain()
    assert len(spy.emails) == 2  # one per distinct title inside the window
    assert len(spy.toasts) == 3  # every occurrence toasts


@pytest.mark.asyncio
async def test_non_critical_does_not_email_or_toast():
    spy = _Spy()
    sink = AlertSink(email_func=spy.email, tray_notify=spy.tray)
    await sink.reconciler_drift(kind="QTY_MISMATCH", symbol="AAPL")  # WARN
    await sink.drain()
    assert spy.emails == [] and spy.toasts == []


@pytest.mark.asyncio
async def test_fanout_failures_never_propagate():
    async def _bad_email(subject, body):
        raise RuntimeError("smtp down")

    def _bad_tray(title, message):
        raise RuntimeError("no tray")

    sink = AlertSink(email_func=_bad_email, tray_notify=_bad_tray)
    await sink.critical_action("KILL_SWITCH_ENGAGED_API", {})  # must not raise
    assert sink.recent[-1].title == "KILL_SWITCH_ENGAGED_API"


# ── AuditLogger.alert_hook ───────────────────────────────────────────────


@pytest.mark.asyncio
async def test_audit_record_invokes_alert_hook(tmp_path):
    from app.modules.audit.audit_logger import AuditLogger

    logger = AuditLogger(audit_dir=tmp_path)
    seen: list[tuple[str, dict]] = []

    async def _hook(action, payload):
        seen.append((action, payload))

    logger.alert_hook = _hook
    await logger.record(action="TRADE_CLOSE_FAILED", payload={"trade_id": 7})
    assert seen == [("TRADE_CLOSE_FAILED", {"trade_id": 7})]


@pytest.mark.asyncio
async def test_broken_alert_hook_never_breaks_the_audit_trail(tmp_path):
    from app.modules.audit.audit_logger import AuditLogger

    logger = AuditLogger(audit_dir=tmp_path)

    async def _boom(action, payload):
        raise RuntimeError("hook exploded")

    logger.alert_hook = _boom
    entry = await logger.record(action="KILL_SWITCH_ENGAGED_API")
    assert entry.entry_hash  # persisted + hashed despite the hook failure
    ok, _detail = logger.verify_chain() if hasattr(logger, "verify_chain") else (True, "")
    assert ok


# ── reconciler degraded episode ──────────────────────────────────────────


class _AuditSpy:
    def __init__(self):
        self.actions: list[str] = []

    async def record(self, *, action, user="system", payload=None):
        self.actions.append(action)


class _BrokenAlpaca:
    async def list_orders(self, **kwargs):
        raise ConnectionError("dns down")


@pytest.mark.asyncio
async def test_reconciler_degraded_after_10_consecutive_errors():
    from app.modules.executor.reconciler import Reconciler

    audit = _AuditSpy()
    rec = Reconciler(
        alpaca=_BrokenAlpaca(), trades=SimpleNamespace(),
        audit_logger=audit,
    )
    for _ in range(9):
        await rec.run_once()
    assert "RECONCILER_DEGRADED" not in audit.actions  # not yet
    await rec.run_once()  # 10th consecutive failure
    assert audit.actions.count("RECONCILER_DEGRADED") == 1
    await rec.run_once()  # 11th — same episode, no re-emit
    await rec.run_once()
    assert audit.actions.count("RECONCILER_DEGRADED") == 1
