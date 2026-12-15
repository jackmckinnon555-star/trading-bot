"""P.101 H — the pre-session checklist: the pure send decision, the
never-twice watermark, blocks that never raise, the INFO-only push, the
acknowledge 409, and PDT view parity with the real order gate."""
from __future__ import annotations

import itertools
from datetime import UTC, datetime, timedelta
from datetime import time as dtime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.modules.ops import session_brief as sb

# Monday 2026-09-14; 12:00 UTC = 08:00 ET, 12:31 UTC = 08:31 ET.
MON_0800 = datetime(2026, 9, 14, 12, 0, tzinfo=UTC)
MON_0831 = datetime(2026, 9, 14, 12, 31, tzinfo=UTC)


def test_decide_weekday_window_once_and_never_backfill():
    d = sb.decide_brief
    assert d(now=MON_0800, watermark=None).reason == "before_send_time"
    assert d(now=MON_0831, watermark=None).send is True
    late = datetime(2026, 9, 14, 19, 0, tzinfo=UTC)                      # 15:00 ET — late boot
    assert d(now=late, watermark=None).send is True
    after = datetime(2026, 9, 14, 20, 5, tzinfo=UTC)                     # 16:05 ET
    assert d(now=after, watermark=None).reason == "session_over"
    assert d(now=datetime(2026, 9, 12, 13, 0, tzinfo=UTC), watermark=None).reason == "weekend"
    assert d(now=MON_0831, watermark={"date": "2026-09-14", "state": "sent"}).send is False
    assert d(now=MON_0831, watermark={"date": "2026-09-14", "state": "sending"}).reason == "already_sending"
    assert d(now=MON_0831, watermark={"date": "2026-09-11", "state": "sent"}).send is True


def test_decide_follows_the_broker_clock_for_holidays_and_early_closes():
    holiday = {"source": "broker", "is_open": False,
               "next_open": "2026-09-15T13:30:00+00:00", "next_close": "2026-09-15T20:00:00+00:00"}
    assert sb.decide_brief(now=MON_0831, watermark=None, clock=holiday).reason == "market_closed_today"
    early = {"source": "broker", "is_open": True, "next_open": None, "next_close": "2026-09-14T17:00:00+00:00"}
    assert sb.decide_brief(now=datetime(2026, 9, 14, 17, 30, tzinfo=UTC), watermark=None, clock=early).reason \
        == "session_over"
    wall = {"source": "wall_clock", "is_open": False, "next_open": "2026-09-15T13:30:00+00:00"}
    assert sb.decide_brief(now=MON_0831, watermark=None, clock=wall).send is True   # wall clock can't prove a holiday


def test_send_time_is_configurable(monkeypatch):
    monkeypatch.setenv("TRA_SESSION_BRIEF_AT", "07:15")
    assert sb.brief_at() == dtime(7, 15)
    monkeypatch.setenv("TRA_SESSION_BRIEF_AT", "garbage")
    assert sb.brief_at() == sb.DEFAULT_AT


class _ES:
    def __init__(self):
        self.data: dict = {}
        self.writes: list = []

    async def get(self, k):
        return self.data.get(k)

    async def set(self, k, v):
        self.data[k] = v
        self.writes.append((k, dict(v) if isinstance(v, dict) else v))


def _bare_state(**kw):
    return SimpleNamespace(settings=SimpleNamespace(mode="PAPER"), engine_state_repo=_ES(), **kw)


@pytest.mark.asyncio
async def test_the_push_is_sent_once_with_a_sending_watermark_first(monkeypatch):
    monkeypatch.setenv("TRA_SESSION_BRIEF_ENABLED", "1")
    monkeypatch.setenv("TRA_SESSION_BRIEF_AT", "08:30")
    sink = SimpleNamespace(session_brief=AsyncMock())
    st = _bare_state(alert_sink=sink)
    assert await sb.run_session_brief_once(st, now=MON_0831) == "sent"
    keys = [(k, v["state"]) for k, v in st.engine_state_repo.writes if k == sb.WATERMARK_KEY]
    assert keys == [(sb.WATERMARK_KEY, "sending"), (sb.WATERMARK_KEY, "sent")]
    title = sink.session_brief.call_args.kwargs["title"]
    assert title == "TRA session brief 2026-09-14" and title.isascii()
    assert await sb.run_session_brief_once(st, now=MON_0831 + timedelta(minutes=5)) == "already_sent"
    assert sink.session_brief.await_count == 1


@pytest.mark.asyncio
async def test_a_crash_mid_send_is_not_retried(monkeypatch):
    monkeypatch.setenv("TRA_SESSION_BRIEF_ENABLED", "1")
    st = _bare_state(alert_sink=SimpleNamespace(session_brief=AsyncMock()))
    st.engine_state_repo.data[sb.WATERMARK_KEY] = {"date": "2026-09-14", "state": "sending"}
    assert await sb.run_session_brief_once(st, now=MON_0831) == "already_sending"
    st.alert_sink.session_brief.assert_not_called()


@pytest.mark.asyncio
async def test_a_failed_push_is_recorded_and_disabled_does_nothing(monkeypatch):
    monkeypatch.setenv("TRA_SESSION_BRIEF_ENABLED", "1")
    st = _bare_state(alert_sink=SimpleNamespace(session_brief=AsyncMock(side_effect=RuntimeError("down"))))
    assert await sb.run_session_brief_once(st, now=MON_0831) == "send_failed"
    assert st.engine_state_repo.data[sb.WATERMARK_KEY]["state"] == "send_failed"
    monkeypatch.setenv("TRA_SESSION_BRIEF_ENABLED", "0")
    assert await sb.run_session_brief_once(_bare_state(), now=MON_0831) == "disabled"


@pytest.mark.asyncio
async def test_every_block_is_present_and_nothing_raises_on_an_empty_state():
    brief = await sb.build_session_brief(SimpleNamespace(), now=MON_0831)
    assert set(brief["blocks"]) == {"health", "readiness", "pdt", "expiring", "positions", "earnings",
                                    "market", "schedule"}
    for name, blk in brief["blocks"].items():
        assert set(blk) == {"ok", "data", "error"}, name
    assert brief["session_date"] == "2026-09-14"
    assert isinstance(brief["attention"], list)
    title, body = sb.push_text(brief)
    assert title.isascii() and body


@pytest.mark.asyncio
async def test_the_schedule_lists_every_strategy_and_todays_events():
    from app.config import Settings
    from app.modules.strategies.registry import _build_suite

    slots = {s.id: SimpleNamespace(strategy=s, enabled=True) for s in _build_suite(Settings(mode="PAPER"))}
    st = SimpleNamespace(orchestrator=SimpleNamespace(slots=slots, _market_clock=None, _market_clock_ts=0.0))
    brief = await sb.build_session_brief(st, now=MON_0831)
    sched = brief["blocks"]["schedule"]["data"]
    assert {w["strategy_id"] for w in sched["strategies"]} == set(slots)
    assert {e["event"] for e in sched["events"]} >= {"intraday_flatten", "daily_report"}
    assert sched["clock"]["source"] == "wall_clock"


@pytest.mark.asyncio
async def test_the_push_is_info_so_it_never_emails_or_toasts():
    from app.modules.notifier.alerts import AlertSink

    email, tray, ntfy = AsyncMock(return_value=True), AsyncMock(), AsyncMock()
    sink = AlertSink(email_func=email, tray_notify=tray, ntfy_topic="t", ntfy_func=ntfy)
    await sink.session_brief(title="TRA session brief 2026-09-14 — x", body="hello")
    await sink.drain(timeout=2.0)
    email.assert_not_called()
    tray.assert_not_called()
    assert sink.recent[-1].severity == "INFO" and sink.recent[-1].title.isascii()


@pytest.mark.asyncio
async def test_acknowledge_is_today_only_and_audited(monkeypatch):
    from app.api import session_brief as api

    audit = SimpleNamespace(record=AsyncMock())
    st = _bare_state(audit_logger=audit)
    req = SimpleNamespace(app=SimpleNamespace(state=st))
    with pytest.raises(HTTPException) as ei:
        await api.acknowledge(req, api.AckIn(session_date="2000-01-03"))
    assert ei.value.status_code == 409
    today = datetime.now(UTC).astimezone(sb.ET).date().isoformat()
    out = await api.acknowledge(req, api.AckIn(session_date=today))
    assert out["acknowledged"]["session_date"] == today
    assert audit.record.call_args.kwargs["action"] == "SESSION_BRIEF_ACKNOWLEDGED"


# ─────────────────────────── PDT view parity ───────────────────────────


@pytest.mark.asyncio
async def test_the_pdt_view_gives_the_same_answer_as_the_order_gate():
    from app.modules.executor.paper import PaperExecutor

    combos = itertools.product(
        [True, False],                 # rule active
        [10_000.0, 30_000.0],          # equity
        [False, True],                 # broker PDT flag
        [None, 0, 2, 3],               # broker daytrade_count (None → own book)
        [0, 1, "raise"],               # own-book count
        [0, 1, "raise"],               # pending
    )
    for active, equity, flagged, broker_count, own, pending in combos:
        async def _own_count(days=5, source="LIVE", _o=own):
            if _o == "raise":
                raise RuntimeError("db")
            return _o

        async def _pending(_p=pending):
            if _p == "raise":
                raise RuntimeError("db")
            return _p

        stub = SimpleNamespace(
            _live_ceilings=SimpleNamespace(pdt_rule_active=active),
            trades=SimpleNamespace(count_same_day_round_trips=_own_count),
            _own_open_pending_day_trades=_pending,
        )
        acct = SimpleNamespace(pattern_day_trader=flagged, daytrade_count=broker_count)
        gate = await PaperExecutor._live_pdt_headroom_block(stub, acct=acct, equity=equity, intraday=True)
        view = await PaperExecutor.pdt_headroom_view(stub, acct=acct, equity=equity)
        assert view["block_reason"] == gate, (active, equity, flagged, broker_count, own, pending, view)
