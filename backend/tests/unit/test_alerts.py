"""AlertSink — covers all four hooks + adapter + dispatch plumbing.

Per pivot plan §T1.C / §P.13.2 acceptance:
> Synthetic 4% drawdown event triggers a Slack-shaped JSON POST in the
> test sink. `tests/unit/test_alerts.py` covers all four hooks.
"""
from __future__ import annotations
import asyncio
import pytest

from app.modules.notifier.alerts import Alert, AlertSink, _format_slack


def _capture():
    """Build a fresh `(captured, send_func)` pair so each test starts clean."""
    captured: list[dict] = []

    async def send(payload: dict) -> None:
        captured.append(payload)

    return captured, send


# ─────────────────────────── per-hook coverage ───────────────────────────


@pytest.mark.asyncio
async def test_breaker_fired_emits_critical_for_flatten():
    captured, send = _capture()
    sink = AlertSink(slack_webhook_url="https://example/x", send_func=send)
    await sink.breaker_fired(
        tier="FLATTEN", loss_pct=-0.05, actions=["kill_engaged"]
    )
    await sink.drain()
    assert len(captured) == 1
    await sink.drain()
    p = captured[0]
    assert p["text"].startswith("[CRITICAL]")
    assert "FLATTEN" in p["text"]
    # Slack attachment color is the CRITICAL red
    assert p["attachments"][0]["color"] == "#ff4d4d"


@pytest.mark.asyncio
async def test_breaker_fired_emits_warn_for_pause():
    captured, send = _capture()
    sink = AlertSink(slack_webhook_url="https://example/x", send_func=send)
    await sink.breaker_fired(tier="PAUSE", loss_pct=-0.03, actions=[])
    await sink.drain()
    p = captured[0]
    assert p["text"].startswith("[WARN]")
    assert p["attachments"][0]["color"] == "#e7a721"


@pytest.mark.asyncio
async def test_kill_switch_engaged_marks_manual_flag():
    captured, send = _capture()
    sink = AlertSink(slack_webhook_url="https://example/x", send_func=send)
    await sink.kill_switch_engaged(reason="OPERATOR_PRESSED_K", manual=True)
    await sink.drain()
    p = captured[0]
    assert "(manual)" in p["text"] or "manual" in p["text"]
    # All kill-switch alerts are CRITICAL.
    assert p["attachments"][0]["color"] == "#ff4d4d"


@pytest.mark.asyncio
async def test_reconciler_drift_includes_symbol_and_kind():
    captured, send = _capture()
    sink = AlertSink(slack_webhook_url="https://example/x", send_func=send)
    await sink.reconciler_drift(
        kind="DB_NOT_IN_BROKER",
        symbol="AAPL",
        details={"trade_id": 42, "broker_qty": 0},
    )
    await sink.drain()
    p = captured[0]
    assert "AAPL" in p["text"]
    await sink.drain()
    fields = {f["title"]: f["value"] for f in p["attachments"][0]["fields"]}
    assert fields["symbol"] == "AAPL"
    assert fields["kind"] == "DB_NOT_IN_BROKER"


@pytest.mark.asyncio
async def test_strategy_decay_flagged_severity_scales_with_level():
    captured, send = _capture()
    sink = AlertSink(slack_webhook_url="https://example/x", send_func=send)
    await sink.strategy_decay_flagged(
        strategy_id="MOMENTUM_V2",
        level="WATCH",
        reasons=["realized<0.75 of backtest"],
    )
    await sink.strategy_decay_flagged(
        strategy_id="MOMENTUM_V2",
        level="AUTO_DISABLE",
        reasons=["sustained 60d decay"],
    )
    await sink.drain()
    assert captured[0]["attachments"][0]["color"] == "#e7a721"   # WATCH → WARN
    assert captured[1]["attachments"][0]["color"] == "#ff4d4d"   # AUTO_DISABLE → CRIT


# ─────────────────────────── adapter for DailyLossBreaker ───────────────────────────


@pytest.mark.asyncio
async def test_breaker_adapter_extracts_tier_from_message():
    """`DailyLossBreaker(notifier=...)` calls a 2-arg callback. The adapter
    parses the breaker's prose message into structured fields so Slack
    rendering still groups by tier."""
    captured, send = _capture()
    sink = AlertSink(slack_webhook_url="https://example/x", send_func=send)
    await sink.as_breaker_notifier(
        "CRITICAL", "DAILY LOSS FLATTEN — 5.20% of starting equity"
    )
    await sink.drain()
    fields = {f["title"]: f["value"] for f in captured[0]["attachments"][0]["fields"]}
    assert fields["tier"] == "FLATTEN"


@pytest.mark.asyncio
async def test_breaker_adapter_handles_kill_24h_marker():
    captured, send = _capture()
    sink = AlertSink(slack_webhook_url="https://example/x", send_func=send)
    await sink.as_breaker_notifier(
        "CRITICAL", "DAILY LOSS KILL 24H — 7.50%; locked"
    )
    await sink.drain()
    fields = {f["title"]: f["value"] for f in captured[0]["attachments"][0]["fields"]}
    assert fields["tier"] == "KILL_24H"


# ─────────────────────────── plumbing: degrade gracefully ───────────────────────────


@pytest.mark.asyncio
async def test_no_webhook_configured_is_silent_no_op():
    """Without slack_webhook_url, every hook is a no-op (still logs to
    structlog, but never reaches the network)."""
    sink = AlertSink()  # no webhook, no send_func
    # All four hooks must run without raising.
    await sink.breaker_fired(tier="WARN", loss_pct=-0.02, actions=[])
    await sink.kill_switch_engaged(reason="test", manual=False)
    await sink.reconciler_drift(kind="DB_NOT_IN_BROKER", symbol="AAPL")
    await sink.strategy_decay_flagged(
        strategy_id="X", level="WATCH", reasons=[]
    )
    # Structured-log fallback still records for auditing.
    assert len(sink.recent) == 4


@pytest.mark.asyncio
async def test_send_failure_does_not_propagate():
    """An alert that crashes the sink must NEVER break the breaker /
    kill-switch path. Any exception is swallowed + logged."""

    async def _explode(_payload: dict) -> None:
        raise RuntimeError("simulated network failure")

    sink = AlertSink(slack_webhook_url="https://example/x", send_func=_explode)
    # Should not raise.
    await sink.breaker_fired(tier="FLATTEN", loss_pct=-0.05, actions=[])


@pytest.mark.asyncio
async def test_send_timeout_does_not_propagate():
    async def _hang(_payload: dict) -> None:
        await asyncio.sleep(10)

    sink = AlertSink(
        slack_webhook_url="https://example/x",
        send_func=_hang,
        timeout_s=0.05,
    )
    await sink.breaker_fired(tier="FLATTEN", loss_pct=-0.05, actions=[])


@pytest.mark.asyncio
async def test_recent_alerts_capped_at_50():
    sink = AlertSink()
    for i in range(75):
        await sink.breaker_fired(
            tier="WARN", loss_pct=-0.02 - i / 1000.0, actions=[]
        )
    assert len(sink.recent) == 50
    # Most recent at the end.
    assert sink.recent[-1].fields["loss_pct"] < sink.recent[0].fields["loss_pct"]


# ─────────────────────────── Slack payload shape ───────────────────────────


def test_slack_payload_has_required_top_level_keys():
    a = Alert(
        kind="BREAKER_FIRED",
        severity="CRITICAL",
        title="t",
        body="b",
        fields={"tier": "FLATTEN", "loss_pct": -0.05},
    )
    p = _format_slack(a)
    assert "text" in p
    assert "attachments" in p
    assert isinstance(p["attachments"], list) and len(p["attachments"]) == 1
    att = p["attachments"][0]
    for required in ("color", "title", "text", "fields", "footer"):
        assert required in att, f"missing {required} in Slack payload"


def test_slack_payload_includes_actions_field_when_present():
    a = Alert(
        kind="BREAKER_FIRED",
        severity="CRITICAL",
        title="t",
        body="b",
        fields={
            "tier": "FLATTEN",
            "loss_pct": -0.05,
            "actions": ["kill_engaged", "kill_24h_flag_written"],
        },
    )
    p = _format_slack(a)
    fields = {f["title"]: f["value"] for f in p["attachments"][0]["fields"]}
    assert "actions" in fields
    assert "kill_engaged" in fields["actions"]
