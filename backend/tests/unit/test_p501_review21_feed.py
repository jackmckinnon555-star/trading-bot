"""P.103 (round 21) — the feed health reads only the stream's own bars.

F1 (feed#0): round 20 measured a websocket-fed (core) symbol from where its
ring's bars ended once a stream bar had cleared its REST-rescue mark. After a
resume that ring bar was a REST bar, and a rescue that re-marked the symbol
before the stream's first 5-min bucket closed recorded the REST bar as "where
the stream stopped": the feed read stopped again and a second
DATA_FEED_DEGRADED (a page in LIVE) was written for one outage. Now
`MarketData` records where the bars the STREAM delivered end
(`_ws_stream_end`, a 1-min bar from its end) and the stream-only ages read only
that, or, for a symbol the stream has not delivered yet, the time this
process began waiting on it. A relaunch therefore never reads a backfilled bar
as the stream's.

feed#1: before the open, today's 9:30 was a `since` in the future, and the
clamp read every core symbol as 0 s old and carried by the rescue. The clamp
now applies only once the open has come, and the rescue counts nothing as
carried outside market hours (it does not run then).

feed#2: the DATA_FEED row written at the close said `core_stream_stopped:
false` for a stream still dead. Outside market hours (and in the open's first
10 minutes) the stream is not judged: the field is None and the row says so.

C1: after a relaunch, the self-heal sweep closed an open DATA_FEED_DEGRADED as
healed on the first healthy read, though no stream bar had arrived in the new
process. On a real broker client it now waits for one.

O1: `AlpacaClient.stream_report()` and `/api/health` `broker_streams` report
per stream whether its supervisor runs and its socket is up, its connects,
its 406 connection-limit refusals and last error, and the bars the stream
delivered — the read-only proof the streams work (P.102).

T1 / T3 (controls): the ATR never counts a bar still forming at the backfill
or the REST poll; a marked ring the poll no longer refills is "lapsed", never
"carried".

Tests named "control" pass on the pre-P.103 code too; every other test fails
there for a behavioural reason (the O1 tests on the missing report).
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import pytest_asyncio

import app.modules.market_data.aggregator as agg_mod
import app.modules.market_data.alpaca_client as ac
from app.api import health
from app.api.health import _today_open_utc, compute_feed_health
from app.db.repos.incident_repo import IncidentRepo
from app.modules.market_data.aggregator import MarketData
from app.modules.ops.incident_ingest import sweep_self_healed
from tests.unit.test_p102_stream_supervisor import (
    _FakeStream,
    _make_client,
    _record_backoff,
    _wait_until,
)
from tests.unit.test_p501_review19_feed import (
    RTH_NOW,
    YESTERDAY_LAST_BAR,
    DemoBroker,
    _Audit,
    _md,
    _PassThroughInstanceCheck,
    _REAL_DATETIME,
    _summary_at,
)
from tests.unit.test_p501_review19_feed import AlpacaClient as _R19Client
from tests.unit.test_p501_review20_feed import (
    STREAM_END,
    _dead_stream,
    _freeze_ingest_clock,
    _live_1m,
    _poll,
)
from tests.unit.test_p501_review20_feed import AlpacaClient as _R20Client

# The O1 tests drive the real stream cycle against fake streams (no socket).
USES_REAL_STREAM_CYCLE = True

# Wednesday 2026-09-16 8:00 ET — the morning after RTH_NOW's session.
WED_PREOPEN = datetime(2026, 9, 16, 12, 0, tzinfo=UTC)
# Tuesday 2026-09-15 16:00:50 ET — the audit loop's first read after the close.
AFTER_CLOSE = datetime(2026, 9, 15, 20, 0, 50, tzinfo=UTC)


class AlpacaClient(_R20Client):
    """The round-20 stand-in (REST `bars()` up to its clock) that can also
    start its streams. The health check keys on the class NAME."""

    async def start_streams(self, *, bar_symbols=()):
        self.streamed = sorted(bar_symbols)


def _freeze_md_clock(monkeypatch, now: datetime) -> None:
    """`MarketData.start()` / `backfill()` / `poll_overflow_bars()` read
    `datetime.now(UTC)`; pin it."""

    class _Frozen(_REAL_DATETIME, metaclass=_PassThroughInstanceCheck):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return now.astimezone().replace(tzinfo=None)
            return now.astimezone(tz)

    monkeypatch.setattr(agg_mod, "datetime", _Frozen)


async def _booted(monkeypatch, boot: datetime):
    """A process started at `boot`: SPY/QQQ on the websocket, RGTI polled;
    the boot backfill filled the rings up to the bucket forming at `boot`.
    The stream has delivered nothing."""
    _freeze_md_clock(monkeypatch, boot)
    broker = AlpacaClient(clock=boot, last_real_bar_ts=boot)
    md = MarketData(alpaca=broker, yfinance=SimpleNamespace(), flexis=SimpleNamespace())
    md.mark_poll_only({"RGTI"})
    await md.start(symbols=["QQQ", "RGTI", "SPY"])
    assert broker.streamed == ["QQQ", "SPY"]
    return md, broker


async def _carried_until_the_close():
    """The stream died after its 10:45 ET bar (ended 10:50); the rescue
    refilled SPY/QQQ at 11:00:30 and last at 15:50:30 ET."""
    md, broker = await _dead_stream(RTH_NOW + timedelta(seconds=30))
    await _poll(md, broker, RTH_NOW + timedelta(seconds=30))
    last = datetime(2026, 9, 15, 19, 50, 30, tzinfo=UTC)
    assert await _poll(md, broker, last) == ["QQQ", "SPY"]
    return md, broker


# ───────────────── F1 — only the stream's own bars ─────────────────


@pytest.mark.asyncio
async def test_a_resuming_stream_is_one_degraded_edge_and_one_recovered_edge():
    """feed#0 — the stream dies after its 10:45 ET bar; the rescue refills
    the core rings (11:00:30, 11:15:30); the stream resumes with 1-min bars
    from 11:26 (delivered 11:27:02). At 11:30:30 the rescue re-selects both
    (their rings' newest REST bar ended 11:20) and re-marks them, before the
    stream's first 5-min bucket closes (11:31:02). Now: one
    DATA_FEED_DEGRADED (11:00:50) and one DATA_FEED_RECOVERED (11:27:50);
    the re-mark records the stream's own last bar (11:30) and the stream is
    measured from it (50 s). Round 20: a second DEGRADED at 11:30:50 (the
    marker read 11:20 from the REST bar: 650 s) and a second RECOVERED at
    11:31:50."""
    md, broker = await _dead_stream(STREAM_END)
    state = SimpleNamespace(alpaca=broker, market_data=md)
    audit = _Audit()
    prev = False
    resume = datetime(2026, 9, 15, 15, 26, tzinfo=UTC)
    remark_at = datetime(2026, 9, 15, 15, 30, tzinfo=UTC)
    checked = False
    for m in range(46):
        t0 = STREAM_END + timedelta(minutes=m)
        bar_ts = t0 - timedelta(minutes=1)
        if bar_ts >= resume:
            for sym in ("QQQ", "SPY"):
                await md._on_live_bar(_live_1m(sym, bar_ts))
        await _poll(md, broker, t0 + timedelta(seconds=30))
        t = t0 + timedelta(seconds=50)
        degraded = compute_feed_health(state, t)[0]
        if degraded and not prev:
            await audit.record(action="DATA_FEED_DEGRADED", payload={"at": t.isoformat()})
        elif prev and not degraded:
            await audit.record(action="DATA_FEED_RECOVERED", payload={"at": t.isoformat()})
        prev = degraded
        if t0 == remark_at:
            # The rescue re-marked both after the resume ...
            assert md.ws_rescued_symbols() == ["QQQ", "SPY"]
            # ... where the STREAM's bars reach (the 11:29 bar ended 11:30) ...
            assert md._ws_rescued == {"QQQ": remark_at, "SPY": remark_at}
            # ... and the stream is measured from its own last bar.
            assert md.ws_bar_ages(
                t, since=_today_open_utc(t), stream_only=True
            ) == {"QQQ": 50.0, "SPY": 50.0}
            checked = True
    assert checked
    assert audit.rows == [
        ("DATA_FEED_DEGRADED", {"at": "2026-09-15T15:00:50+00:00"}),
        ("DATA_FEED_RECOVERED", {"at": "2026-09-15T15:27:50+00:00"}),
    ]


@pytest.mark.asyncio
async def test_a_one_minute_stream_bar_counts_from_its_end():
    """A 1-min stream bar (11:00, delivered 11:01) is the stream delivering:
    the stream-only age counts from its end (30 s at 11:01:30), although its
    5-min bucket has not closed and the ring holds nothing. Round 20: None
    (the ring was the only source)."""
    broker = _R19Client()
    md = await _md(broker, core={"SPY": None}, poll_only={})
    await md._on_live_bar(_live_1m("SPY", RTH_NOW))
    t = RTH_NOW + timedelta(minutes=1, seconds=30)
    assert md.ws_bar_ages(t, stream_only=True) == {"SPY": 30.0}
    assert md.stream_bar_seen() is True


@pytest.mark.asyncio
async def test_a_relaunch_reads_neither_the_backfill_as_the_stream_nor_an_instant_outage(
    monkeypatch,
):
    """The app starts at 11:00 ET; its backfill fills the core rings up to
    the forming 11:00 bucket (ends 11:05) and the stream delivers nothing.
    Now: at 11:06 the stream is 360 s old (since the boot), not stopped yet;
    at 11:11 it is 660 s old and the feed reads degraded. Round 20: the
    backfilled bar read as the stream's — 60 s at 11:06, 360 s and healthy
    at 11:11."""
    boot = RTH_NOW
    md, broker = await _booted(monkeypatch, boot)
    assert md.rings.get("SPY").last("5Min").ts == boot
    state = SimpleNamespace(alpaca=broker, market_data=md)

    t = boot + timedelta(minutes=6)
    broker._last_real_bar_ts = t - timedelta(seconds=20)
    assert md.ws_bar_ages(t, since=_today_open_utc(t), stream_only=True) == {
        "QQQ": 360.0,
        "SPY": 360.0,
    }
    assert compute_feed_health(state, t)[0] is False

    t = boot + timedelta(minutes=11)
    broker._last_real_bar_ts = t - timedelta(seconds=20)
    assert health.core_feed_state(state, t) == (660, 2, 2)
    assert compute_feed_health(state, t)[0] is True
    assert md.stream_bar_seen() is False


@pytest.mark.asyncio
async def test_a_symbol_subscribed_after_the_streams_start_is_waited_on_from_then(
    monkeypatch,
):
    """Streams start at 11:00 with SPY; IWM is subscribed at 11:03. At 11:05
    the stream has delivered neither: SPY is 300 s old, IWM 120 s. Round 20:
    SPY read 0 (its backfilled bar) and IWM None (no ring bar)."""
    boot = RTH_NOW
    _freeze_md_clock(monkeypatch, boot)
    broker = AlpacaClient(clock=boot, last_real_bar_ts=boot)
    md = MarketData(alpaca=broker, yfinance=SimpleNamespace(), flexis=SimpleNamespace())
    await md.start(symbols=["SPY"])
    _freeze_md_clock(monkeypatch, boot + timedelta(minutes=3))
    await md.update_subscriptions(["IWM"])
    t = boot + timedelta(minutes=5)
    assert md.ws_bar_ages(t, stream_only=True) == {"IWM": 120.0, "SPY": 300.0}


# ───────────────── feed#1 — before the open ─────────────────


@pytest.mark.asyncio
async def test_before_the_open_the_core_ages_are_real_and_nothing_is_carried():
    """feed#1 — the rescue carried SPY/QQQ until the close; the stream is
    still dead at 8:00 ET the next morning. Now: the core age is measured
    from the stream's last bar (21 h 10 min), both symbols count stale and
    the rescue carries none (it does not run before the open). Round 20:
    (0, 0, 2) and 2 carried — today's 9:30, still ahead, was the clamp."""
    md, broker = await _carried_until_the_close()
    state = SimpleNamespace(alpaca=broker, market_data=md)
    assert health.core_feed_state(state, WED_PREOPEN) == (76200, 2, 2)
    assert health.core_rest_rescue(state, WED_PREOPEN) == (0, 2, None)


@pytest.mark.asyncio
async def test_the_summary_before_the_open_does_not_report_a_live_stream(monkeypatch):
    """feed#1 / feed#2 — the same morning's health summary: green (nothing
    is judged before the open), the core age real, both stale, none
    carried, the stream not judged (None). Round 20: core_bar_age_s 0,
    core_symbols_stale 0, 2 carried and core_stream_stopped false."""
    md, broker = await _carried_until_the_close()
    body = await _summary_at(monkeypatch, WED_PREOPEN, md, broker)
    assert body["overall"] == "green"
    assert body["reasons"] == []
    assert body["core_bar_age_s"] == 76200
    assert body["core_symbols_stale"] == 2
    assert body["core_symbols"] == 2
    assert body["core_symbols_rest_rescued"] == 0
    assert body["core_stream_stopped"] is None


# ───────────────── feed#2 — the stream is not judged off hours ─────────────────


@pytest.mark.asyncio
async def test_the_row_written_after_the_close_does_not_say_the_stream_is_fine():
    """feed#2 — 16:00:50 ET, the stream dead since 10:50: the audit loop's
    DATA_FEED row says the stream is not judged (None) and how old its last
    bar is. Round 20: core_stream_stopped false, no note, 2 carried."""
    md, broker = await _carried_until_the_close()
    state = SimpleNamespace(alpaca=broker, market_data=md)
    p = health.feed_audit_payload(state, AFTER_CLOSE, bar_age_s=620, data_source="live")
    assert p == {
        "bar_age_s": 620,
        "data_source": "live",
        "core_bar_age_s": 18650,
        "core_symbols_stale": 2,
        "core_symbols": 2,
        "core_stream_stopped": None,
        "core_symbols_rest_rescued": 0,
        "core_rest_rescue_lapsed": 2,
        "note": (
            "The websocket stream is only judged in market hours (from 10 "
            "minutes after the open), so this row does not say whether it is "
            "delivering. The newest core bar from the stream ended 18650 s ago."
        ),
        # P.103 round 23 — updated: why the stream is not judged (written
        # after the close here).
        "stream_not_judged": "market_closed",
    }


@pytest.mark.asyncio
async def test_the_summary_after_the_close_leaves_the_stream_unjudged(monkeypatch):
    """feed#2 — the summary at 16:00:50 ET: core_stream_stopped None (not
    judged), not false. Round 20: false."""
    md, broker = await _carried_until_the_close()
    body = await _summary_at(monkeypatch, AFTER_CLOSE, md, broker)
    assert body["core_stream_stopped"] is None
    assert body["core_bar_age_s"] == 18650


@pytest.mark.asyncio
async def test_the_open_s_first_ten_minutes_leave_the_stream_unjudged():
    """feed#2 — 9:35 ET with only yesterday's stream bars: not judged yet
    (None), and the row says the stream's newest bar is yesterday's (it
    ended at 16:00 ET: 63 300 s ago). Round 20: false."""
    broker = _R19Client(last_real_bar_ts=datetime(2026, 9, 15, 13, 34, tzinfo=UTC))
    md = await _md(broker, core={"SPY": YESTERDAY_LAST_BAR, "QQQ": YESTERDAY_LAST_BAR}, poll_only={})
    state = SimpleNamespace(alpaca=broker, market_data=md)
    now = datetime(2026, 9, 15, 13, 35, tzinfo=UTC)
    p = health.feed_audit_payload(state, now, bar_age_s=60, data_source="live")
    assert p["core_stream_stopped"] is None
    assert p["note"].endswith("The newest core bar from the stream ended 63300 s ago.")


@pytest.mark.asyncio
async def test_a_row_after_the_close_says_when_the_stream_never_delivered(monkeypatch):
    """feed#2 — a process started at 11:00 ET whose stream delivered
    nothing: the row after the close says so rather than quoting an age
    for a bar that never came. Round 20: no note."""
    md, broker = await _booted(monkeypatch, RTH_NOW)
    state = SimpleNamespace(alpaca=broker, market_data=md)
    p = health.feed_audit_payload(state, AFTER_CLOSE, bar_age_s=None, data_source="live")
    assert p["core_stream_stopped"] is None
    assert p["note"].endswith(
        "The stream has delivered no core bar since the app started."
    )


@pytest.mark.asyncio
async def test_in_market_hours_the_row_still_says_the_stream_stopped():
    """control — 11:00:40 ET, the rescue carrying both: the row keeps the
    round-20 verdict and note (stopped, 2 carried). Passes on both."""
    t = RTH_NOW + timedelta(seconds=30)
    md, broker = await _dead_stream(t)
    await _poll(md, broker, t)
    state = SimpleNamespace(alpaca=broker, market_data=md)
    p = health.feed_audit_payload(state, t + timedelta(seconds=10), bar_age_s=10, data_source="live")
    assert p["core_stream_stopped"] is True
    assert p["core_symbols_rest_rescued"] == 2
    assert p["note"].startswith("None of the 2 core symbols has a 5-minute bar")


# ───────────────── C1 — the sweep waits for a stream bar ─────────────────


@pytest.mark.asyncio
async def test_the_startup_sweep_waits_for_a_stream_bar_in_this_process(db, monkeypatch):
    """C1 — DATA_FEED_DEGRADED is open from the previous process; the app
    relaunches at 11:00 ET and its stream delivers nothing. At 11:02 the
    feed reads healthy (the stream is only 120 s old): the sweep leaves the
    incident OPEN. The first stream bar arrives: the next sweep resolves it.
    Round 20: resolved at 11:02 — the backfilled bars read as a live
    stream."""
    repo = IncidentRepo(db)
    await repo.upsert_occurrence(
        action="DATA_FEED_DEGRADED", payload={}, ts=RTH_NOW - timedelta(minutes=20)
    )
    md, broker = await _booted(monkeypatch, RTH_NOW)
    state = SimpleNamespace(
        incident_repo=repo, trades_repo=None, reconciler=None, audit_logger=None,
        open_incidents=None, alpaca=broker, market_data=md,
    )
    broker._last_real_bar_ts = RTH_NOW + timedelta(minutes=2)
    _freeze_ingest_clock(monkeypatch, RTH_NOW + timedelta(minutes=2))
    assert await sweep_self_healed(state) == 0
    (inc,) = await repo.list_recent()
    assert inc.status == "OPEN"

    await md._on_live_bar(_live_1m("SPY", RTH_NOW + timedelta(minutes=2)))
    _freeze_ingest_clock(monkeypatch, RTH_NOW + timedelta(minutes=3, seconds=5))
    assert await sweep_self_healed(state) == 1
    (inc,) = await repo.list_recent()
    assert inc.status == "RESOLVED"


@pytest.mark.asyncio
async def test_the_sweep_on_a_demo_broker_is_unchanged(db, monkeypatch):
    """control — DEMO's broker has its own feed state machine and no
    websocket stream: a healthy read in market hours still resolves the
    incident. Passes on both."""
    repo = IncidentRepo(db)
    await repo.upsert_occurrence(
        action="DATA_FEED_DEGRADED", payload={}, ts=RTH_NOW - timedelta(minutes=20)
    )
    broker = DemoBroker(last_real_bar_ts=RTH_NOW)
    md = await _md(broker, core={"SPY": RTH_NOW - timedelta(minutes=5)}, poll_only={})
    state = SimpleNamespace(
        incident_repo=repo, trades_repo=None, reconciler=None, audit_logger=None,
        open_incidents=None, alpaca=broker, market_data=md,
    )
    _freeze_ingest_clock(monkeypatch, RTH_NOW + timedelta(seconds=30))
    assert await sweep_self_healed(state) == 1


# ───────────────── O1 — the stream report ─────────────────


@pytest_asyncio.fixture
async def stream_client(monkeypatch):
    monkeypatch.setattr(ac, "TradingStream", _FakeStream)
    monkeypatch.setattr(ac, "StockDataStream", _FakeStream)
    c = _make_client()
    try:
        yield c
    finally:
        await asyncio.wait_for(c.stop_streams(), timeout=5)


def _sdk_bar(k: int) -> SimpleNamespace:
    return SimpleNamespace(
        symbol="SPY", timestamp=RTH_NOW + timedelta(minutes=k),
        open=20.0, high=20.1, low=19.9, close=20.0, volume=500.0,
        vwap=None, trade_count=None,
    )


@pytest.mark.asyncio
async def test_the_stream_report_counts_connects_406s_and_stream_bars(
    stream_client, monkeypatch
):
    """O1 — the data stream is refused twice with 406 (connection limit),
    then connects; the trade-updates stream connects at once. The report
    says both run and are up, one connect each, two 406s on the data
    stream (its last error), and then the two bars the stream delivered.
    Round 20: no report."""
    _record_backoff(monkeypatch, delay=0.05)

    class _Limited(_FakeStream):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self.connect_errors = [
                ValueError("connection limit exceeded"),
                ValueError("connection limit exceeded"),
            ]

    monkeypatch.setattr(ac, "StockDataStream", _Limited)
    await stream_client.start_streams(bar_symbols=["SPY"])
    trade, data = stream_client._trading_stream, stream_client._data_stream
    assert await _wait_until(lambda: data.consuming == 1 and trade.consuming == 1)

    rep = stream_client.stream_report()
    d, t = rep["streams"]["data_stream"], rep["streams"]["trading_stream"]
    assert (d["running"], d["connected"], d["connects"], d["reconnects_406"]) == (
        True, True, 1, 2,
    )
    assert d["last_error_kind"] == "connection_limit_406"
    assert d["last_error_at"] is not None and d["last_connected_at"] is not None
    assert (t["running"], t["connected"], t["connects"], t["reconnects_406"]) == (
        True, True, 1, 0,
    )
    assert t["last_error_kind"] is None
    assert (rep["stream_bars_received"], rep["last_stream_bar_at"]) == (0, None)
    assert rep["circuit_failures"] == 0

    await stream_client._on_bar(_sdk_bar(0))
    await stream_client._on_bar(_sdk_bar(1))
    rep = stream_client.stream_report()
    assert rep["stream_bars_received"] == 2
    assert rep["last_stream_bar_at"] is not None


@pytest.mark.asyncio
async def test_the_stream_report_says_a_stream_stopped_for_its_data_plan(
    stream_client, monkeypatch
):
    """O1 — a data plan that does not cover the feed stops the data stream
    for good (P.102): the report says it is not running, never connected,
    and why. Round 20: no report."""

    class _NoPlan(_FakeStream):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self.connect_errors = [ValueError("insufficient subscription")]

    monkeypatch.setattr(ac, "StockDataStream", _NoPlan)
    await stream_client.start_streams(bar_symbols=["SPY"])

    def _data_task_done() -> bool:
        return all(
            t.done() for t in stream_client._stream_tasks
            if t.get_name() == "alpaca_data_stream"
        ) and any(t.get_name() == "alpaca_data_stream" for t in stream_client._stream_tasks)

    assert await _wait_until(_data_task_done)
    d = stream_client.stream_report()["streams"]["data_stream"]
    assert (d["running"], d["connected"], d["connects"]) == (False, False, 0)
    assert d["last_error_kind"] == "insufficient_subscription"


@pytest.mark.asyncio
async def test_api_health_carries_the_broker_streams_report():
    """O1 — `/api/health` carries the broker's stream report verbatim
    (`broker_streams`), None for a broker without one (DEMO). Round 20:
    no key."""
    from unittest.mock import AsyncMock

    from app.api.health import health as health_endpoint

    rep = {"streams": {"data_stream": {"running": True}}, "stream_bars_received": 7,
           "last_stream_bar_at": None, "circuit_failures": 0}

    def _state(alpaca):
        md = SimpleNamespace(
            alpaca=alpaca, anthropic=None, finnhub=None,
            flexis=SimpleNamespace(enabled=False),
        )
        return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(market_data=md)))

    broker = SimpleNamespace(
        health=AsyncMock(return_value={"status": "OK"}), stream_report=lambda: rep
    )
    body = await health_endpoint(_state(broker))
    assert body["broker_streams"] == rep

    demo = SimpleNamespace(health=AsyncMock(return_value={"status": "OK"}))
    body = await health_endpoint(_state(demo))
    assert body["broker_streams"] is None


# ───────────────── T1 / T3 — pins ─────────────────


@pytest.mark.asyncio
async def test_the_backfill_and_the_rest_poll_never_count_a_forming_bar_in_the_atr(
    monkeypatch,
):
    """control (T1) — at 11:02 ET the 11:00 bucket is still forming: the
    boot backfill and the REST poll put it in the rings (the strategies read
    it) but not in the ATR, which counts the three completed bars. Pins that
    both call sites pass `complete_before`. Passes on both."""
    now = RTH_NOW + timedelta(minutes=2)
    _freeze_md_clock(monkeypatch, now)
    broker = AlpacaClient(clock=now, last_real_bar_ts=now)
    md = MarketData(alpaca=broker, yfinance=SimpleNamespace(), flexis=SimpleNamespace())
    md.mark_poll_only({"RGTI"})
    await md.update_subscriptions(["RGTI", "SPY"])
    await md.backfill(["SPY"])
    assert md.rings.get("SPY").last("5Min").ts == RTH_NOW
    assert len(md._atr14["SPY"]._seed_buf) == 3
    assert await md.poll_overflow_bars() == 4
    assert md.rings.get("RGTI").last("5Min").ts == RTH_NOW
    assert len(md._atr14["RGTI"]._seed_buf) == 3


@pytest.mark.asyncio
async def test_a_marked_ring_the_poll_no_longer_refills_is_lapsed_not_carried():
    """control (T3) — the poll succeeds but its answer no longer carries
    QQQ: SPY is refilled (carried), QQQ's ring has no bar that ended in the
    last 15 minutes (lapsed), and the row says so. Passes on both."""
    t = RTH_NOW + timedelta(seconds=30)
    md, broker = await _dead_stream(t)
    await _poll(md, broker, t)
    full = broker.bars

    async def _without_qqq(symbols, **kw):
        data = await full(symbols, **kw)
        return {s: v for s, v in data.items() if s != "QQQ"}

    broker.bars = _without_qqq
    for m in range(1, 21):
        await _poll(md, broker, t + timedelta(minutes=m))
    now = t + timedelta(minutes=20, seconds=30)
    state = SimpleNamespace(alpaca=broker, market_data=md)
    assert health.core_rest_rescue(state, now) == (1, 1, None)
    p = health.feed_audit_payload(state, now, bar_age_s=30, data_source="live")
    assert p["core_stream_stopped"] is True
    assert (p["core_symbols_rest_rescued"], p["core_rest_rescue_lapsed"]) == (1, 1)
    assert "The REST poll has not refilled 1 of them in the last 15 minutes." in p["note"]


# ───────────────── F1b — a rebuild keeps the stream's record ─────────────────


@pytest.mark.asyncio
async def test_a_rebuild_keeps_a_dead_streams_record(monkeypatch):
    """F1b — the stream died after its 10:45 ET bar; at 11:20 ET an in-app
    Restart (or a mode switch) rebuilds market data. The rebuilt instance
    keeps where the stream's bars reached: at 11:21 the stream is still
    1860 s old and the feed still reads degraded, so no false
    DATA_FEED_RECOVERED closes the outage's incident. Without the carry the
    rebuilt instance measured from the rebuild (60 s: healthy)."""
    md1, _broker1 = await _dead_stream(STREAM_END)
    rebuild = datetime(2026, 9, 15, 15, 20, tzinfo=UTC)
    _freeze_md_clock(monkeypatch, rebuild)
    broker2 = AlpacaClient(clock=rebuild, last_real_bar_ts=rebuild)
    md2 = MarketData(alpaca=broker2, yfinance=SimpleNamespace(), flexis=SimpleNamespace())
    md2.mark_poll_only({"RGTI"})
    md2.adopt_stream_history(md1._ws_stream_end, md1._ws_watch_since)
    await md2.start(symbols=["QQQ", "RGTI", "SPY"])
    t = rebuild + timedelta(minutes=1)
    assert md2.ws_bar_ages(t, since=_today_open_utc(t), stream_only=True) == {
        "QQQ": 1860.0,
        "SPY": 1860.0,
    }
    assert compute_feed_health(SimpleNamespace(alpaca=broker2, market_data=md2), t)[0] is True
    # A stream bar on the new instance recovers it (the later end wins).
    await md2._on_live_bar(_live_1m("SPY", rebuild + timedelta(minutes=1)))
    assert md2.ws_bar_ages(
        rebuild + timedelta(minutes=2, seconds=10), stream_only=True
    )["SPY"] == 10.0


def test_both_rebuild_branches_carry_the_stream_record():
    """F1b — soft_restart captures the old market data's stream record
    before replacing it, and both rebuild branches (DEMO, PAPER/LIVE) hand
    it to the new instance before `start()`."""
    import inspect
    import re

    import app.api.settings as settings_mod

    src = inspect.getsource(settings_mod)
    assert "state._prior_ws_stream = (" in src
    adopts = [m.start() for m in re.finditer(r"market_data\.adopt_stream_history\(", src)]
    starts = [m.start() for m in re.finditer(r"await market_data\.start\(", src)]
    assert len(adopts) == 2 and len(starts) == 2
    for a, s in zip(adopts, starts, strict=True):
        assert a < s and s - a < 400
