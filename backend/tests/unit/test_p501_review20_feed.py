"""P.101 review 20 — a dead websocket stream can no longer be hidden by the
REST rescue that refills its bars (LOOPS19-3, CLM19-FEED-1,
R19-FEED-RESCUE-MASKS-DEAD-STREAM).

Round 19 judged the websocket-fed (core) symbols by the age of the last
5-min bar in their rings, and in the same round let the small-cap poll push
REST bars into those rings for any core symbol past 600 s. Both used 600 s,
so the refill reset the age the check read: a dead stream read healthy
except for the minute between a symbol crossing 600 s and the next poll, and
the audit loop either wrote DEGRADED/RECOVERED pairs every 10-15 minutes or
nothing at all, depending on the two loops' phase.

Now the first REST bar pushed into a core symbol's ring records where the
stream's own bars stopped (`MarketData._ws_rescued`); the health check reads
`ws_bar_ages(stream_only=True)`, which measures a rescued symbol from there
until the stream delivers a bar for it again (`_on_live_bar` clears it). So
the health summary, the DATA_FEED edge and the self-heal sweep keep reading
the stream as stopped while the rescue runs, and the summary names the
stream (`websocket_bars_stopped`) and the rescue
(`rest_rescue_core_symbols_<n>`, `core_symbols_rest_rescued`: only the core
symbols the poll is actually keeping current). A rescue that lapsed (the poll
erroring, or a marked ring no longer refilled) is `rest_rescue_failing`,
never counted as refilling. The rescue cadence is unchanged (a core ring is
refilled once its bars are more than 10 minutes old).

Also here (R20-ATR-REPUSH): the REST poll re-pushes the newest bar every
minute; each re-push used to add another true-range observation to the ATR
and fold the bar again into the 15-min / 1-hour rolls. The ATR now counts
each 5-min bucket once (and a REST / backfill bar only once complete), and a
same-timestamp replacement rebuilds its rolls.

Tests named "control" pass on the pre-round-20 code too, or fail there only
on a name round 20 added (each says which); every other test fails on the
pre-round-20 code for a behavioural reason.
"""
from __future__ import annotations

import inspect
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

import app.modules.ops.incident_ingest as ingest
from app.api.health import _today_open_utc, compute_feed_health
from app.db.repos.incident_repo import IncidentRepo
from app.modules.market_data.models import Bar
from app.modules.ops.incident_ingest import sweep_self_healed
from tests.unit.test_p501_review19_feed import (
    RTH_NOW,
    _PassThroughInstanceCheck,
    _Audit,
    _bar,
    _md,
    _REAL_DATETIME,
    _summary_at,
)
from tests.unit.test_p501_review19_feed import AlpacaClient as _R19Client
from tests.unit.test_p501_review19_feed import DemoBroker

# The stream's last 5-min bar opened 14:45 UTC and ended 14:50 (10:50 ET).
STREAM_LAST = datetime(2026, 9, 15, 14, 45, tzinfo=UTC)
STREAM_END = STREAM_LAST + timedelta(minutes=5)


def _floor5(t: datetime) -> datetime:
    return t.replace(minute=t.minute - t.minute % 5, second=0, microsecond=0)


class AlpacaClient(_R19Client):
    """The round-19 stand-in plus a REST `bars()` that answers with the
    last four 5-min buckets up to its clock (the one still forming
    included when `forming`), and stamps the broker-wide last-bar time as
    the real client does. ``fail``: every REST call raises (HTTP 429). (The
    health check keys on the class NAME, so this stays AlpacaClient.)"""

    fail = False

    def __init__(self, *, clock: datetime, forming: bool = True, **kw):
        super().__init__(**kw)
        self.clock = clock
        self.forming = forming
        self.bar_calls: list[list[str]] = []

    async def bars(self, symbols, *, timeframe="5Min", start=None, end=None):
        if self.fail:
            raise RuntimeError("HTTP 429 Too Many Requests")
        syms = sorted(symbols)
        self.bar_calls.append(syms)
        cur = _floor5(self.clock)
        last = cur if self.forming else cur - timedelta(minutes=5)
        self._last_real_bar_ts = self.clock
        return {
            s: [_bar(s, last - timedelta(minutes=5 * k), 20.0) for k in (3, 2, 1, 0)]
            for s in syms
        }


async def _poll(md, broker, now: datetime) -> list[str]:
    """One cycle of lifespan's `_smallcap_rest_poll` in market hours."""
    broker.clock = now
    extra = md.stale_ws_symbols(max_age_s=600, now=now, since=_today_open_utc(now))
    await md.poll_overflow_bars(extra=extra)
    return extra


async def _dead_stream(now: datetime, *, forming: bool = True):
    """SPY/QQQ ride the websocket, whose last bars ended at STREAM_END;
    RGTI is REST-polled."""
    broker = AlpacaClient(clock=now, forming=forming, last_real_bar_ts=now)
    md = await _md(
        broker,
        core={"SPY": STREAM_LAST, "QQQ": STREAM_LAST},
        poll_only={"RGTI": _floor5(now) - timedelta(minutes=5)},
    )
    return md, broker


def _live_1m(sym: str, ts: datetime) -> Bar:
    return Bar(
        symbol=sym, timeframe="1Min", ts=ts,
        open=20.0, high=20.1, low=19.9, close=20.0, volume=500.0,
    )


# ───────────────── 1. the summary while the rescue carries the core ─────────────────


@pytest.mark.asyncio
async def test_the_rest_rescue_does_not_turn_a_dead_stream_green(monkeypatch):
    """15:00:30: SPY/QQQ stream bars ended 10.5 minutes ago, so the poll
    fetches them over REST (the 15:00 bucket lands in their rings). At
    15:00:40 the summary still reads the stream as stopped: amber, the
    stream and the rescue named, the core age measured from the stream's
    own last bar (640 s), 2 of 2 core symbols rescued. The strategies' rings
    hold the REST bars. Round 19: green, core_bar_age_s 0 - the rescue's
    bars read as a live stream."""
    poll_at = RTH_NOW + timedelta(seconds=30)
    md, broker = await _dead_stream(poll_at)
    assert await _poll(md, broker, poll_at) == ["QQQ", "SPY"]
    assert md.rings.get("SPY").last("5Min").ts == _floor5(poll_at)

    body = await _summary_at(monkeypatch, RTH_NOW + timedelta(seconds=40), md, broker)
    assert body["overall"] == "amber"
    assert body["feed_degraded"] is True
    assert body["reasons"] == [
        "feed_degraded", "websocket_bars_stopped", "rest_rescue_core_symbols_2",
    ]
    assert body["core_bar_age_s"] == 640
    assert body["core_symbols_stale"] == 2
    assert body["core_symbols"] == 2
    assert body["core_stream_stopped"] is True
    assert body["core_symbols_rest_rescued"] == 2
    # The broker-wide stamp (set by the REST call) still reads fresh.
    assert body["most_recent_bar_age_s"] == 10
    assert body["data_source"] == "live"


@pytest.mark.asyncio
@pytest.mark.parametrize("forming", [True, False], ids=["forming-bar", "completed-only"])
@pytest.mark.parametrize(
    ("poll_s", "audit_s"),
    [(20, 40), (45, 30)],
    ids=["audit-after-poll", "audit-before-poll"],
)
async def test_a_dead_stream_is_one_degraded_edge_for_the_whole_hour(
    poll_s, audit_s, forming
):
    """The stream stops after its 14:45 bar; from 14:50 the poll and the
    audit-cache loop each run once a minute (lifespan's edge rule) for an
    hour. Now: one DATA_FEED_DEGRADED at the first audit past 15:00:00 (the
    stream's last bar ended 14:50), the feed reads degraded at every audit
    after it, and no DATA_FEED_RECOVERED. Round 19, by phase: a DEGRADED/RECOVERED
    pair every 10-15 minutes (audit before the poll), or no DATA_FEED row at
    all (audit after it)."""
    start = STREAM_END
    md, broker = await _dead_stream(start, forming=forming)
    state = SimpleNamespace(alpaca=broker, market_data=md)
    audit = _Audit()
    prev = False
    degraded_audits = 0
    for m in range(60):
        t0 = start + timedelta(minutes=m)
        steps = sorted([("poll", poll_s), ("audit", audit_s)], key=lambda s: s[1])
        for kind, s in steps:
            t = t0 + timedelta(seconds=s)
            if kind == "poll":
                await _poll(md, broker, t)
                continue
            degraded = compute_feed_health(state, t)[0]
            if degraded and not prev:
                await audit.record(action="DATA_FEED_DEGRADED", payload={"at": t.isoformat()})
            elif prev and not degraded:
                await audit.record(action="DATA_FEED_RECOVERED", payload={"at": t.isoformat()})
            prev = degraded
            degraded_audits += int(degraded)
    first = STREAM_END + timedelta(minutes=10, seconds=audit_s)
    assert audit.rows == [("DATA_FEED_DEGRADED", {"at": first.isoformat()})]
    assert degraded_audits == 50


@pytest.mark.asyncio
async def test_the_stream_delivering_again_recovers_once_and_the_rescue_lets_go(monkeypatch):
    """The rescue carries SPY and QQQ (degraded). A websocket 1-min bar
    for SPY arrives: the next read is healthy and SPY is no longer rescued;
    QQQ is still counted stale and rescued. Round 19: healthy already while
    the rescue carried both, before any stream bar."""
    t = RTH_NOW + timedelta(seconds=30)
    md, broker = await _dead_stream(t)
    state = SimpleNamespace(alpaca=broker, market_data=md)
    await _poll(md, broker, t)
    t2 = t + timedelta(minutes=1)
    await _poll(md, broker, t2)
    assert compute_feed_health(state, t2 + timedelta(seconds=5))[0] is True
    assert md.ws_rescued_symbols() == ["QQQ", "SPY"]

    await md._on_live_bar(_live_1m("SPY", _floor5(t2)))
    assert md.ws_rescued_symbols() == ["QQQ"]
    assert compute_feed_health(state, t2 + timedelta(seconds=10))[0] is False
    t3 = t2 + timedelta(minutes=1)
    # Both rings hold fresh REST bars: the rescue fetches neither (unchanged).
    assert await _poll(md, broker, t3) == []
    assert broker.bar_calls[-1] == ["RGTI"]
    body = await _summary_at(monkeypatch, t3 + timedelta(seconds=5), md, broker)
    assert body["overall"] == "green"
    assert body["core_stream_stopped"] is False
    assert body["core_symbols_stale"] == 1
    assert body["core_symbols_rest_rescued"] == 1


# ───────────────── 2. the self-heal sweep and the audit payload ─────────────────


def _freeze_ingest_clock(monkeypatch, now: datetime) -> None:
    class _Frozen(_REAL_DATETIME, metaclass=_PassThroughInstanceCheck):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return now.astimezone().replace(tzinfo=None)
            return now.astimezone(tz)

    monkeypatch.setattr(ingest, "datetime", _Frozen)


@pytest.mark.asyncio
async def test_the_sweep_keeps_data_feed_degraded_open_while_the_rescue_carries_the_core(
    db, monkeypatch
):
    """DATA_FEED_DEGRADED opened at 15:00:40; at 15:05 the rescue is still
    carrying both core symbols: the self-heal sweep leaves it OPEN. After a
    websocket bar for SPY it resolves it. Round 19: resolved at 15:05 - the
    REST bars read as a healthy feed."""
    repo = IncidentRepo(db)
    t = RTH_NOW + timedelta(seconds=30)
    md, broker = await _dead_stream(t)
    await _poll(md, broker, t)
    await repo.upsert_occurrence(
        action="DATA_FEED_DEGRADED", payload={}, ts=t + timedelta(seconds=10)
    )
    for m in range(1, 5):
        await _poll(md, broker, t + timedelta(minutes=m))
    state = SimpleNamespace(
        incident_repo=repo, trades_repo=None, reconciler=None, audit_logger=None,
        open_incidents=None, alpaca=broker, market_data=md,
    )
    _freeze_ingest_clock(monkeypatch, RTH_NOW + timedelta(minutes=5))
    assert await sweep_self_healed(state) == 0
    (inc,) = await repo.list_recent()
    assert inc.status == "OPEN"

    await md._on_live_bar(_live_1m("SPY", _floor5(RTH_NOW + timedelta(minutes=5))))
    _freeze_ingest_clock(monkeypatch, RTH_NOW + timedelta(minutes=5, seconds=20))
    assert await sweep_self_healed(state) == 1
    (inc,) = await repo.list_recent()
    assert inc.status == "RESOLVED"


@pytest.mark.asyncio
async def test_the_feed_audit_payload_names_the_stream_and_the_rescue():
    """The DATA_FEED_DEGRADED payload (lifespan's audit-cache loop now
    builds it with `feed_audit_payload`) says the stream stopped, how many
    core symbols the rescue carries, and why the strategies still get bars;
    it carries no incident fingerprint key. Fails on round 19 first on the
    core freshness itself (the REST bars reset the age: (0, 0, 2)), then on
    the new name; the lifespan pin fails there too."""
    from app.api import health

    t = RTH_NOW + timedelta(seconds=30)
    md, broker = await _dead_stream(t)
    await _poll(md, broker, t)
    state = SimpleNamespace(alpaca=broker, market_data=md)
    now = t + timedelta(seconds=10)
    assert health.core_feed_state(state, now) == (640, 2, 2)
    p = health.feed_audit_payload(state, now, bar_age_s=10, data_source="live")
    assert p == {
        "bar_age_s": 10,
        "data_source": "live",
        "core_bar_age_s": 640,
        "core_symbols_stale": 2,
        "core_symbols": 2,
        "core_stream_stopped": True,
        "core_symbols_rest_rescued": 2,
        "core_rest_rescue_lapsed": 0,
        "note": (
            "None of the 2 core symbols has a 5-minute bar from the websocket "
            "stream that ended in the last 10 minutes of market hours. The "
            "REST poll is refilling 2 of them whenever they have no bar that "
            "ended in the last 10 minutes, so the strategies are reading REST "
            "bars for those symbols (up to about 15 minutes old) until the "
            "stream delivers again."
        ),
    }
    assert not {"strategy_id", "symbol", "key"} & set(p)

    import app.lifespan as lifespan_mod

    src = inspect.getsource(lifespan_mod)
    assert "feed_audit_payload(" in src
    assert '"core_bar_age_s": _core_age' not in src


# ───────────────────────────────── controls ─────────────────────────────────


@pytest.mark.asyncio
async def test_an_alive_stream_with_one_thin_symbol_rescued_stays_green(monkeypatch):
    """control (new keys) — SPY's stream bars arrive; IWM had no bar for 45
    minutes, so the poll rescues it. The stream is alive: green, reasons
    [], IWM counted stale and rescued, the core age from SPY's stream bar.
    Round 19 is green too; it fails only on the new keys."""
    now = RTH_NOW
    broker = AlpacaClient(clock=now, last_real_bar_ts=now)
    md = await _md(
        broker,
        core={"SPY": None, "IWM": now - timedelta(minutes=50)},
        poll_only={"RGTI": None},
    )
    # SPY's stream bar (ended 2 min ago) is fresh; only IWM is stale.
    await md._on_live_bar(_bar("SPY", now - timedelta(minutes=7)))
    assert await _poll(md, broker, now) == ["IWM"]
    body = await _summary_at(monkeypatch, now, md, broker)
    assert body["overall"] == "green"
    assert body["reasons"] == []
    assert body["feed_degraded"] is False
    assert body["core_stream_stopped"] is False
    assert body["core_symbols_stale"] == 1
    assert body["core_symbols_rest_rescued"] == 1
    assert md.ws_rescued_symbols() == ["IWM"]


@pytest.mark.asyncio
@pytest.mark.parametrize("forming", [True, False], ids=["forming-bar", "completed-only"])
async def test_the_rescue_still_refills_a_core_ring_only_once_it_is_ten_minutes_stale(
    forming,
):
    """control — the rescue's cadence is round 19's: over 40 minutes of a
    dead stream the poll fetches SPY only when SPY's ring (REST bars
    included) has no bar that ended in the last 600 s, never every minute.
    Passes on both."""
    md, broker = await _dead_stream(STREAM_END, forming=forming)
    fetched_at_ring_age: list[float] = []
    for m in range(40):
        t = STREAM_END + timedelta(minutes=m, seconds=20)
        ring_age = md.ws_bar_ages(t, since=_today_open_utc(t))["SPY"]
        if "SPY" in await _poll(md, broker, t):
            fetched_at_ring_age.append(ring_age)
    assert 2 <= len(fetched_at_ring_age) <= 4
    assert all(a > 600 for a in fetched_at_ring_age)


@pytest.mark.asyncio
async def test_poll_only_symbols_are_never_marked_as_rescued():
    """control (new name) — the small caps' own REST bars are their feed,
    not a rescue."""
    now = RTH_NOW
    md, broker = await _dead_stream(now)
    await md.poll_overflow_bars()
    assert md.rings.get("RGTI").last("5Min").ts == _floor5(now)
    assert md.ws_rescued_symbols() == []


@pytest.mark.asyncio
async def test_a_rescued_symbol_is_measured_from_where_its_stream_stopped():
    """control (new names) — after the rescue, the stream-only ages measure
    from the end of the stream's last bar (not the REST bars), `since` still
    clamps them, and a symbol whose ring held nothing stays None; the ring
    ages (what the strategies and the rescue read) see the REST bars."""
    now = RTH_NOW + timedelta(seconds=30)
    broker = AlpacaClient(clock=now, last_real_bar_ts=now)
    md = await _md(broker, core={"SPY": STREAM_LAST, "IWM": None}, poll_only={})
    await _poll(md, broker, now)
    assert md.ws_rescued_symbols() == ["IWM", "SPY"]
    later = now + timedelta(minutes=3)
    assert md.ws_bar_ages(later, stream_only=True) == {"IWM": None, "SPY": 810.0}
    assert md.ws_bar_ages(
        later, since=later - timedelta(minutes=2), stream_only=True
    ) == {"IWM": None, "SPY": 120.0}
    # The 15:00 REST bar has not ended yet: the rings read fresh.
    assert md.ws_bar_ages(later) == {"IWM": 0.0, "SPY": 0.0}
    # The REST bars are in the ring for the strategies.
    assert md.rings.get("IWM").last("5Min").ts == _floor5(now)


@pytest.mark.asyncio
async def test_off_hours_a_rescued_core_is_not_amber(monkeypatch):
    """control (new key core_stream_stopped) — a rescue marker left from the
    session does not colour the badge at 18:30 ET (no bar is expected off
    hours). P.103 (feed#2) — updated: off hours the stream is
    not judged, so `core_stream_stopped` is None (it read False, which
    said the stream was fine)."""
    t = RTH_NOW + timedelta(seconds=30)
    md, broker = await _dead_stream(t)
    await _poll(md, broker, t)
    evening = datetime(2026, 9, 15, 22, 30, tzinfo=UTC)
    body = await _summary_at(monkeypatch, evening, md, broker)
    assert body["overall"] == "green"
    assert body["feed_degraded"] is False
    assert body["core_stream_stopped"] is None


@pytest.mark.asyncio
async def test_a_demo_broker_reports_no_stream_state(monkeypatch):
    """control (new keys) — DEMO's broker is not read through the core
    rings: both new fields are None (not applicable), never False or 0."""
    now = RTH_NOW
    broker = DemoBroker(last_real_bar_ts=now - timedelta(seconds=30))
    md = await _md(broker, core={"SPY": now - timedelta(minutes=45)}, poll_only={})
    body = await _summary_at(monkeypatch, now, md, broker)
    assert body["overall"] == "green"
    assert body["core_stream_stopped"] is None
    assert body["core_symbols_rest_rescued"] is None
    assert body["core_rest_rescue_failing"] is None


# ───────────────── 3. a rescue that lapsed is reported as failing ─────────────────


@pytest.mark.asyncio
async def test_a_failing_rest_poll_is_never_reported_as_refilling(monkeypatch):
    """The rescue refills SPY/QQQ once at 15:00:30, then every REST call
    fails for 30 minutes (the rings go 25+ minutes stale). The badge must
    not say the rescue is carrying them: no rest_rescue_core_symbols_*
    reason, rescued 0, rest_rescue_failing, and the note names the failing
    poll instead of 'is refilling'. Round 19: reasons were only
    [feed_degraded] (the rescue was not told apart at all)."""
    from app.api import health

    t = RTH_NOW + timedelta(seconds=30)
    broker = AlpacaClient(clock=t, last_real_bar_ts=t)
    md = await _md(
        broker,
        core={"SPY": STREAM_LAST, "QQQ": STREAM_LAST},
        poll_only={"RGTI": _floor5(t) - timedelta(minutes=5)},
    )
    assert await _poll(md, broker, t) == ["QQQ", "SPY"]
    broker.fail = True
    for m in range(1, 31):
        await _poll(md, broker, t + timedelta(minutes=m))
    now = t + timedelta(minutes=30, seconds=10)
    body = await _summary_at(monkeypatch, now, md, broker)
    assert body["reasons"] == [
        "feed_degraded", "websocket_bars_stopped", "rest_rescue_failing",
    ]
    assert body["core_symbols_rest_rescued"] == 0
    assert body["core_rest_rescue_failing"] is True
    state = SimpleNamespace(alpaca=broker, market_data=md)
    note = health.feed_audit_payload(state, now, bar_age_s=None, data_source="live")[
        "note"
    ]
    assert "is refilling" not in note
    assert "The REST poll that would refill them is failing (HTTP 429" in note


@pytest.mark.asyncio
async def test_markers_left_from_yesterday_never_read_as_a_rescue_today(monkeypatch):
    """control (new names: the markers and the audit payload are round-20
    surfaces) — markers set on Tuesday outlive the night (only a stream bar
    clears them). On Wednesday the REST poll fails from the open and the stream is
    still dead: at 9:40:30 ET the note must not claim anything is being
    refilled."""
    from app.api import health

    t = RTH_NOW + timedelta(seconds=30)
    broker = AlpacaClient(clock=t, last_real_bar_ts=t)
    md = await _md(
        broker, core={"SPY": STREAM_LAST, "QQQ": STREAM_LAST}, poll_only={}
    )
    await _poll(md, broker, t)
    assert md.ws_rescued_symbols() == ["QQQ", "SPY"]
    broker.fail = True
    wed = datetime(2026, 9, 16, 13, 40, 30, tzinfo=UTC)  # 9:40:30 ET
    await _poll(md, broker, wed)
    state = SimpleNamespace(alpaca=broker, market_data=md)
    p = health.feed_audit_payload(state, wed, bar_age_s=None, data_source="live")
    assert p["core_stream_stopped"] is True
    assert p["core_symbols_rest_rescued"] == 0
    assert "is refilling" not in p["note"]
    assert "failing" in p["note"]


# ───────────────── 4. the ATR and the rolls count each bar once ─────────────────


@pytest.mark.asyncio
async def test_repeated_polls_of_the_same_bars_count_each_bucket_once_in_the_atr():
    """R20-ATR-REPUSH — the poll's window overlaps on purpose, so the
    newest bar is re-pushed every minute. Round 19 added a true-range
    observation per re-push (a probe of 2 h of polling read about half the
    true ATR, loosening SMALL_CAP_RUNNER's range/ATR entry gate). Now five
    more identical polls leave the ATR exactly as the first one did."""
    now = RTH_NOW
    broker = AlpacaClient(clock=now, forming=False, last_real_bar_ts=now)
    md = await _md(broker, core={}, poll_only={"RGTI": None})
    await md.poll_overflow_bars()
    atr = md._atr14["RGTI"]
    first = (list(atr._seed_buf), atr.value, atr._prev_close)
    for _ in range(5):
        await md.poll_overflow_bars()
    assert (list(atr._seed_buf), atr.value, atr._prev_close) == first


def test_a_forming_bar_is_counted_in_the_atr_once_it_is_complete():
    """control (new keyword complete_before) — R20-ATR-REPUSH: a REST /
    backfill bar still forming is not counted; its completed version is,
    once, with the completed range."""
    from app.modules.market_data.aggregator import MarketData

    md = MarketData.__new__(MarketData)
    from collections import defaultdict

    from app.modules.risk.atr import WilderATR

    md._atr14 = defaultdict(lambda: WilderATR(period=14))
    ts = datetime(2026, 9, 15, 15, 0, tzinfo=UTC)
    forming = Bar(symbol="X", timeframe="5Min", ts=ts, open=10, high=10.2,
                  low=9.9, close=10.1, volume=100.0)
    md._update_atr(forming, complete_before=ts + timedelta(minutes=2))
    assert md._atr14["X"]._seed_buf == []
    done = Bar(symbol="X", timeframe="5Min", ts=ts, open=10, high=10.6,
               low=9.7, close=10.3, volume=300.0)
    md._update_atr(done, complete_before=ts + timedelta(minutes=6))
    md._update_atr(done, complete_before=ts + timedelta(minutes=7))
    assert md._atr14["X"]._seed_buf == [pytest.approx(0.9)]


def test_a_replaced_bar_is_not_folded_into_the_rolls_again():
    """R20-ATR-REPUSH — re-pushing the :10 bar (the 15-minute bar's last)
    three times: round 19 appended a duplicate 15-min bar per re-push and
    doubled the 1-hour volume. Now one 15-min bar and the 1-hour bucket
    holds each 5-min bar's volume once, with the replacement's values."""
    from app.modules.market_data.ring import SymbolRing

    ring = SymbolRing(symbol="X")
    t0 = datetime(2026, 9, 15, 15, 0, tzinfo=UTC)
    for k in range(3):
        ring.push_5m(_bar("X", t0 + timedelta(minutes=5 * k), 10.0 + k))
    assert len(ring.bars_15m) == 1
    for _ in range(3):
        ring.push_5m(_bar("X", t0 + timedelta(minutes=10), 12.0))
    replaced = Bar(symbol="X", timeframe="5Min", ts=t0 + timedelta(minutes=10),
                   open=12.0, high=13.0, low=11.5, close=12.5, volume=250.0)
    ring.push_5m(replaced)
    assert len(ring.bars_15m) == 1
    b15 = ring.bars_15m[-1]
    assert b15.volume == 100.0 + 100.0 + 250.0
    assert b15.high == 13.0 and b15.close == 12.5
    assert ring._bucket_1h.volume == 100.0 + 100.0 + 250.0
