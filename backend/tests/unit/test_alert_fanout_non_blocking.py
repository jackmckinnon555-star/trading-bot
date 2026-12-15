"""P.95 P1 — a hung alert sink must not stall the caller.

`AlertSink._dispatch` awaited the email send (`wait_for(..., 30.0)`) and
the Slack send (`wait_for(..., 5.0)`) INLINE, so a hung SMTP added up to
35 seconds to whatever awaited `audit_logger.record`.

Why that matters more than it sounds: the audit hook fires for
`TRADE_CLOSE_FAILED`, which is recorded inside the max-hold sweep, which
runs inside `_run_exit_management` on the orchestrator tick — the same
tick that drives the 15:55 EOD flatten. So the worst-case coupling was
that the network outage which CAUSED the critical event also delayed the
flatten responding to it.

The sends move to background tasks. What must NOT change:
  * the structured log line and the `recent` append stay synchronous —
    they are the audit trail when no sink is configured;
  * the P.90 review invariant that the email rate-limit stamp is written
    only AFTER a send that did not visibly fail (stamping before meant a
    failed send consumed the whole 30-minute budget and the next episode
    delivered nothing at all);
  * in-flight tasks are tracked, so they are not garbage-collected
    mid-send.
"""
from __future__ import annotations

import asyncio

import pytest

from app.modules.notifier.alerts import AlertSink


def _critical(sink: AlertSink, title: str = "KILL_SWITCH_ENGAGED"):
    return sink.critical_action(title, {"reason": "test"})


@pytest.mark.asyncio
async def test_record_returns_promptly_when_the_email_sink_hangs():
    """The headline. Pre-fix this took ~30s."""
    hang = asyncio.Event()

    async def _hanging_email(_subject, _html):
        await hang.wait()
        return True

    sink = AlertSink(email_func=_hanging_email)
    try:
        await asyncio.wait_for(_critical(sink), timeout=2.0)
    finally:
        hang.set()
        await sink.drain(timeout=2.0)


@pytest.mark.asyncio
async def test_a_hung_alert_does_not_delay_the_next_audit_write():
    hang = asyncio.Event()

    async def _hanging_email(_s, _h):
        await hang.wait()
        return True

    sink = AlertSink(email_func=_hanging_email)
    try:
        await asyncio.wait_for(_critical(sink, "A"), timeout=2.0)
        await asyncio.wait_for(_critical(sink, "B"), timeout=2.0)
    finally:
        hang.set()
        await sink.drain(timeout=2.0)


@pytest.mark.asyncio
async def test_the_structured_trail_is_written_synchronously():
    """`recent` is the audit trail when no sink is configured — it must be
    populated by the time `record` returns, not whenever a task lands."""
    hang = asyncio.Event()

    async def _hanging_email(_s, _h):
        await hang.wait()
        return True

    sink = AlertSink(email_func=_hanging_email)
    try:
        await asyncio.wait_for(_critical(sink), timeout=2.0)
        assert sink.recent, "the alert history was not updated synchronously"
    finally:
        hang.set()
        await sink.drain(timeout=2.0)


@pytest.mark.asyncio
async def test_email_rate_limit_still_only_stamps_after_a_successful_send():
    """P.90 review invariant — must survive the move to a background task.

    A FAILED send (often the same outage that caused the alert) must not
    consume the 30-minute budget, or the next episode delivers nothing.
    """
    attempts: list[str] = []

    async def _failing_email(subject, _html):
        attempts.append(subject)
        raise RuntimeError("smtp unreachable")

    sink = AlertSink(email_func=_failing_email)
    await _critical(sink, "SAME_TITLE")
    await sink.drain(timeout=2.0)
    await _critical(sink, "SAME_TITLE")
    await sink.drain(timeout=2.0)

    assert len(attempts) == 2, (
        "a failed send consumed the rate-limit budget, so the second "
        f"episode was never attempted: {attempts}"
    )


@pytest.mark.asyncio
async def test_a_successful_send_does_stamp_the_rate_limit():
    attempts: list[str] = []

    async def _ok_email(subject, _html):
        attempts.append(subject)
        return True

    sink = AlertSink(email_func=_ok_email)
    await _critical(sink, "SAME_TITLE")
    await sink.drain(timeout=2.0)
    await _critical(sink, "SAME_TITLE")
    await sink.drain(timeout=2.0)

    assert len(attempts) == 1, (
        f"the 30-minute per-title rate limit stopped working: {attempts}"
    )


@pytest.mark.asyncio
async def test_rapid_duplicates_cannot_race_past_the_rate_limit():
    """Regression on the fix's own first cut.

    Moving the send to a background task broke the rate limit by itself:
    the per-title check read a stamp the task had not written yet, so N
    rapid duplicates all passed the check and all sent — exactly the inbox
    storm the limit exists to prevent. The slot is now RESERVED
    synchronously at dispatch and released only if the send fails.
    """
    attempts: list[str] = []
    gate = asyncio.Event()

    async def _slow_ok_email(subject, _html):
        attempts.append(subject)
        await gate.wait()
        return True

    sink = AlertSink(email_func=_slow_ok_email)
    # Fire three identical criticals before ANY send can complete.
    for _ in range(3):
        await _critical(sink, "STORM")
    gate.set()
    await sink.drain(timeout=2.0)

    assert len(attempts) == 1, (
        f"{len(attempts)} emails sent for one title inside the window — the "
        "rate limit raced"
    )


@pytest.mark.asyncio
async def test_inflight_tasks_are_tracked_and_drainable():
    """Untracked `create_task` results can be garbage-collected mid-send."""
    started = asyncio.Event()
    release = asyncio.Event()

    async def _slow_email(_s, _h):
        started.set()
        await release.wait()
        return True

    sink = AlertSink(email_func=_slow_email)
    await _critical(sink)
    await asyncio.wait_for(started.wait(), timeout=2.0)
    assert sink.inflight_count() >= 1, "the send task is not tracked"
    release.set()
    await sink.drain(timeout=2.0)
    assert sink.inflight_count() == 0
