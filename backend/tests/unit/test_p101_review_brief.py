"""P.101 adversarial review — session brief findings.

  * S1 — the watermark says "sent" only when something was delivered; a
    channel-less push, a refused push and an unconfirmed push are recorded as
    what they are, and only a refused push is retried (bounded).
  * S2 — a kill flag that lasts days is not described as expiring within 24h.
  * S3 — a PDT refusal with unknown headroom still reaches the attention list.
  * S4 — the GET does not serve the morning's brief all day.
  * M4 — when the LIVE account can't be read, the brief's PDT view says the
    order gate refuses, instead of reporting headroom from the own book.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.modules.notifier.alerts import AlertSink
from app.modules.ops import session_brief as sb
from tests.unit.test_p101_session_brief import MON_0831, _bare_state


@pytest.fixture(autouse=True)
def _enabled(monkeypatch):
    monkeypatch.setenv("TRA_SESSION_BRIEF_ENABLED", "1")
    monkeypatch.setenv("TRA_SESSION_BRIEF_AT", "08:30")


@pytest.mark.asyncio
async def test_no_alert_channel_is_not_recorded_as_sent():
    st = _bare_state(alert_sink=AlertSink())
    assert await sb.run_session_brief_once(st, now=MON_0831) == "no_channel"
    assert st.engine_state_repo.data[sb.WATERMARK_KEY]["state"] == "no_channel"
    assert st.alert_sink.recent[-1].kind == "SESSION_BRIEF"   # still visible in-app
    # Not retried: nothing to deliver to.
    assert await sb.run_session_brief_once(st, now=MON_0831 + timedelta(minutes=10)) == "already_no_channel"


@pytest.mark.asyncio
async def test_a_refused_push_is_recorded_and_retried_a_bounded_number_of_times():
    calls = []

    async def ntfy(req):
        calls.append(req)
        raise RuntimeError("ntfy HTTP 503")

    st = _bare_state(alert_sink=AlertSink(ntfy_topic="t", ntfy_func=ntfy))
    t = MON_0831
    assert await sb.run_session_brief_once(st, now=t) == "send_failed"
    # Too soon to retry.
    assert (await sb.run_session_brief_once(st, now=t + timedelta(minutes=1))).startswith("already_")
    assert await sb.run_session_brief_once(st, now=t + timedelta(minutes=6)) == "send_failed"
    assert await sb.run_session_brief_once(st, now=t + timedelta(minutes=12)) == "send_failed"
    # Three attempts, then it stops.
    assert (await sb.run_session_brief_once(st, now=t + timedelta(minutes=20))).startswith("already_")
    assert len(calls) == 3


@pytest.mark.asyncio
async def test_a_push_that_timed_out_mid_send_is_not_retried():
    async def ntfy(req):
        await asyncio.sleep(10)

    sink = AlertSink(ntfy_topic="t", ntfy_func=ntfy, timeout_s=0.05)
    st = _bare_state(alert_sink=sink)
    assert await sb.run_session_brief_once(st, now=MON_0831) == "send_unconfirmed"
    assert (await sb.run_session_brief_once(st, now=MON_0831 + timedelta(minutes=30))).startswith("already_")


@pytest.mark.asyncio
async def test_a_delivered_push_is_sent():
    ntfy = AsyncMock()
    st = _bare_state(alert_sink=AlertSink(ntfy_topic="t", ntfy_func=ntfy))
    assert await sb.run_session_brief_once(st, now=MON_0831) == "sent"
    ntfy.assert_awaited_once()


def test_a_multi_day_kill_flag_is_not_described_as_expiring_today():
    brief = {"blocks": {"expiring": {"ok": True, "error": None, "data": {"items": [
        {"key": "kill_flag", "label": "Kill flag (KILL_7D)", "expired": False,
         "expires_at": (MON_0831 + timedelta(days=6)).isoformat()},
    ]}}}}
    lines = sb.attention_lines(brief)
    assert lines and all("within 24h" not in ln for ln in lines)
    assert any("Kill flag (KILL_7D)" in ln and "active until" in ln for ln in lines)


def test_a_pdt_refusal_with_unknown_headroom_needs_attention():
    brief = {"blocks": {"pdt": {"ok": True, "error": None, "data": {
        "applies": True, "headroom": None, "block_reason": "pdt:count_unavailable(TimeoutError)"}}}}
    lines = sb.attention_lines(brief)
    assert any("count_unavailable" in ln for ln in lines)


@pytest.mark.asyncio
async def test_the_brief_get_rebuilds_a_stale_cached_brief(monkeypatch):
    from app.api import session_brief as api

    builds = []

    async def fake_build(state, *, now=None):
        builds.append(1)
        n = datetime.now(UTC)
        return {"session_date": n.astimezone(sb.ET).date().isoformat(), "generated_at": n.isoformat(),
                "mode": "PAPER", "blocks": {}, "attention": []}

    monkeypatch.setattr(api, "build_session_brief", fake_build)
    st = _bare_state()
    req = SimpleNamespace(app=SimpleNamespace(state=st))
    await api.session_brief(req)
    await api.session_brief(req)
    assert len(builds) == 1                     # fresh cache is reused
    st.session_brief_cache["generated_at"] = (datetime.now(UTC) - timedelta(minutes=10)).isoformat()
    await api.session_brief(req)
    assert len(builds) == 2                     # a stale one is rebuilt


@pytest.mark.asyncio
async def test_the_pdt_view_says_the_gate_refuses_when_the_account_cannot_be_read():
    async def boom():
        raise RuntimeError("broker down")

    ex = SimpleNamespace(alpaca=SimpleNamespace(get_account=boom), pdt_headroom_view=AsyncMock())
    st = SimpleNamespace(executor=ex, orchestrator=SimpleNamespace(_cached_equity=20_000.0))
    blk = await sb._pdt_block(st, "LIVE")
    assert (blk["data"] or {}).get("block_reason", "").startswith("account_read_failed")
    ex.pdt_headroom_view.assert_not_called()
    lines = sb.attention_lines({"blocks": {"pdt": blk}})
    assert any("refused" in ln for ln in lines)


@pytest.mark.asyncio
async def test_the_pdt_view_matches_the_gate_on_zero_equity():
    async def acct():
        return SimpleNamespace(equity=0.0, pattern_day_trader=False, daytrade_count=0)

    ex = SimpleNamespace(alpaca=SimpleNamespace(get_account=acct), pdt_headroom_view=AsyncMock())
    blk = await sb._pdt_block(SimpleNamespace(executor=ex, orchestrator=None), "LIVE")
    assert (blk["data"] or {}).get("block_reason") == "equity:zero_or_negative"
