"""P.101 review 19 — the live check's feed and self-heal half: the websocket
fed (core) symbols' own bar freshness in the health summary, the
reconciler's heartbeat, the recovery audits that close their incidents (and
only their own), and the market-data poll/backfill outcomes.

1. Core feed freshness. The feed watchdog read the broker's last-bar stamp,
   which ANY REST fetch sets: the small-cap poll runs every minute, so a
   websocket stream that delivered nothing left the core symbols' 5-min bars
   frozen while the feed read healthy. `MarketData.ws_bar_ages` /
   `stale_ws_symbols` read the rings of the websocket-fed symbols only (the
   poll-only small caps are excluded), and `build_health_summary` reports
   `core_bar_age_s` / `core_symbols_stale` / `core_symbols` and reads the
   feed degraded (amber, reason `feed_degraded`) in RTH when no core symbol
   has a bar that ended in the last 10 minutes (or none since the open, past
   the open's first 10 minutes). Round 18 read green: the REST stamp was 30 s
   old. Controls: off hours, the first 10 minutes after the open, one thin
   core symbol among fresh ones, and a DEMO broker stay green; the
   `ws_bar_ages` / `stale_ws_symbols` unit pins (new names).
2. Reconciler heartbeat. Each pass bumps `reconciler` with
   expected_interval_s = max(120, interval) and the pass's broker-read
   error (a list_orders or list_positions failure; None after a clean
   pass); start() registers the loop (note_spawned, a task named
   "reconciler"), stop() unregisters it (note_stopped). Round 18 had no
   reconciler heartbeat at all. The heartbeat repo is set on the attribute
   the constructor kwarg fills (a control pins the kwarg), so the
   pre-round-19 code is measured on its loop, not on the new kwarg.
3. Incident self-heal. A clean pass after a degraded episode audits
   RECONCILER_RECOVERED (once), which now resolves the open
   RECONCILER_DEGRADED incident; LOOP_HEARTBEAT_DEAD is critical
   (`_CRITICAL_EXACT`: a CRITICAL incident per loop, an alert, a red
   summary); LOOP_HEARTBEAT_RECOVERED with payload key=breaker_loop resolves
   only the breaker_loop incident, not the reconciler's: `auto_resolve`
   narrows a keyed recovery (strategy_id / symbol / key) to its own
   fingerprint, so STRATEGY_TICK_RECOVERED for one strategy no longer closes
   another strategy's STRATEGY_TICK_STALLED. The self-heal sweep closes
   RECONCILER_DEGRADED once the reconciler read the broker cleanly after it.
   Controls: a keyless recovery still closes every variant; the sweep keeps
   the incident open without a later clean pass.
4. Aggregator. `poll_overflow_bars` records its outcome (`last_poll_error`
   / `last_poll_ok_at`; the poll never raises, so its loop could not report
   a failure) and fetches `extra` symbols in the same call (controls: new
   names only). `backfill_daily_cache` judges "still missing" by what THIS
   run refreshed, so an entry left from an earlier run gets the yfinance
   rescue (round 18 treated it as cached and never retried it), and records
   `last_backfill` {requested, refreshed, cached, not_refreshed}.

Tests named "control" pass on the pre-round-19 code too, or fail there only
on a name round 19 added (each says which); every other test fails on the
pre-round-19 code for a behavioural reason and passes now.
"""
from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import app.api.health as health
from app.api.health import (
    build_health_summary,
    is_critical_audit_action,
    is_critical_in_context,
)
from app.db.repos.heartbeat_repo import HeartbeatRepo
from app.db.repos.incident_repo import IncidentRepo
from app.db.repos.trades_repo import TradesRepo
from app.modules.executor.reconciler import Reconciler
from app.modules.market_data.aggregator import MarketData
from app.modules.market_data.models import Bar
from app.modules.ops.incident_ingest import (
    make_critical_audit_fanout,
    sweep_self_healed,
)

# ───────────────────────── shared helpers ─────────────────────────

_REAL_DATETIME = datetime

# Tuesday 2026-09-15: 11:00 ET (EDT, UTC-4) and the day's 9:30 ET open.
RTH_NOW = datetime(2026, 9, 15, 15, 0, tzinfo=UTC)
OPEN_UTC = datetime(2026, 9, 15, 13, 30, tzinfo=UTC)
# Monday 2026-09-14 15:55 ET: yesterday's last 5-min bar (ends at the close).
YESTERDAY_LAST_BAR = datetime(2026, 9, 14, 19, 55, tzinfo=UTC)


class _PassThroughInstanceCheck(type):
    def __instancecheck__(cls, obj):
        return isinstance(obj, _REAL_DATETIME)


def _freeze_health_clock(monkeypatch, now: datetime) -> None:
    """The summary reads `datetime.now(UTC)`; pin it (isinstance checks on
    real datetimes keep working)."""

    class _FrozenDatetime(_REAL_DATETIME, metaclass=_PassThroughInstanceCheck):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return now.astimezone().replace(tzinfo=None)
            return now.astimezone(tz)

    monkeypatch.setattr(health, "datetime", _FrozenDatetime)


def _bar(sym: str, ts: datetime, close: float = 10.0) -> Bar:
    return Bar(
        symbol=sym, timeframe="5Min", ts=ts,
        open=close, high=close + 0.1, low=close - 0.1, close=close, volume=100.0,
    )


class AlpacaClient:
    """Stands in for the real broker client. The core-feed check and the
    websocket cap warning key on the class name (DEMO's broker has its own
    feed state machine and is not read through the rings)."""

    data_provider = "alpaca-iex"

    def __init__(self, *, last_real_bar_ts: datetime | None = None):
        # Stamped by ANY bar fetch, the small-cap REST poll included.
        self._last_real_bar_ts = last_real_bar_ts
        self.data_source = "live"
        self.ws_forwarded: list[str] | None = None

    def on_bar(self, cb) -> None:
        pass

    async def update_bar_subscriptions(self, symbols) -> None:
        self.ws_forwarded = sorted(symbols)


class DemoBroker(AlpacaClient):
    pass


async def _md(
    broker,
    *,
    core: dict[str, datetime | None],
    poll_only: dict[str, datetime | None],
) -> MarketData:
    """A MarketData whose `core` symbols ride the websocket and whose
    `poll_only` symbols are REST-polled, each ring holding one 5-min bar
    opened at the given time (None: no bar at all).

    P.103 (F1) — a core bar is delivered as the STREAM delivers it
    (`_on_live_bar`): the health check now counts only bars the stream
    delivered, and a bar pushed straight into a ring is a REST / backfill
    bar. (On the pre-P.103 code this is the same ring push.)"""
    md = MarketData(alpaca=broker, yfinance=SimpleNamespace(), flexis=SimpleNamespace())
    md.mark_poll_only(set(poll_only))
    await md.update_subscriptions(sorted(set(core) | set(poll_only)))
    for sym, ts in core.items():
        if ts is not None:
            await md._on_live_bar(_bar(sym, ts))
    for sym, ts in poll_only.items():
        if ts is not None:
            md.rings.push_5m(_bar(sym, ts))
    return md


def _summary_state(md, broker, *, mode: str = "PAPER") -> SimpleNamespace:
    """Everything else in the summary reads green."""

    async def _get(_key):
        return None

    return SimpleNamespace(
        engine=SimpleNamespace(
            running=True, paused=False, kill=SimpleNamespace(killed=False)
        ),
        engine_state_repo=SimpleNamespace(get=_get),
        audit_cache_ready=True,
        audit_errors_1h_cached=0,
        audit_warnings_1h_cached=0,
        audit_critical_1h_cached=0,
        last_trade_entry_ts_cached=None,
        orchestrator=SimpleNamespace(slots={}, rth_only=False, skip_counts={}),
        settings=SimpleNamespace(mode=mode, honor_registered_holds_multi_day=True),
        wiring_report={"status": "ok", "gaps": [], "acknowledged": []},
        open_incidents=0,
        installer_scan_cache=(time.monotonic(), None),
        internet_ok=True,
        clock_skew_s=0,
        db_size_mb=10,
        alpaca=broker,
        market_data=md,
    )


async def _summary_at(monkeypatch, now: datetime, md, broker) -> dict:
    _freeze_health_clock(monkeypatch, now)
    return await build_health_summary(_summary_state(md, broker))


def test_the_pinned_clock_is_a_tuesday_morning_session():
    """control — the fixture times: RTH_NOW is Tuesday 11:00 ET, OPEN_UTC
    its 9:30 ET open (passes on both)."""
    from zoneinfo import ZoneInfo

    et = RTH_NOW.astimezone(ZoneInfo("America/New_York"))
    assert (et.weekday(), et.hour, et.minute) == (1, 11, 0)
    o = OPEN_UTC.astimezone(ZoneInfo("America/New_York"))
    assert (o.hour, o.minute) == (9, 30)


# ───────────────── 1. core feed freshness (health summary) ─────────────────


@pytest.mark.asyncio
async def test_frozen_core_bars_in_rth_read_amber_although_the_rest_poll_keeps_the_stamp_fresh(
    monkeypatch,
):
    """SPY/QQQ (websocket) last bars ended 40 minutes ago; the poll-only
    RGTI has a bar that just ended and the REST poll stamped the broker 30 s
    ago. Now: amber, `feed_degraded`, the core numbers say why (the fresh
    poll-only symbol is not counted: counted, it would read the feed
    healthy). Round 18: green. (P.101 review 20 — the reasons also name the
    stream: `websocket_bars_stopped`; no rescue ran, so no rescue reason.)"""
    now = RTH_NOW
    broker = AlpacaClient(last_real_bar_ts=now - timedelta(seconds=30))
    md = await _md(
        broker,
        core={"SPY": now - timedelta(minutes=45), "QQQ": now - timedelta(minutes=45)},
        poll_only={"RGTI": now - timedelta(minutes=5)},
    )
    body = await _summary_at(monkeypatch, now, md, broker)
    assert body["overall"] == "amber"
    assert body["reasons"] == ["feed_degraded", "websocket_bars_stopped"]
    assert body["feed_degraded"] is True
    # The broker-wide stamp alone reads fresh.
    assert body["most_recent_bar_age_s"] == 30
    assert body["data_source"] == "live"
    assert body["core_bar_age_s"] == 40 * 60
    assert body["core_symbols_stale"] == 2
    assert body["core_symbols"] == 2
    # Only the websocket-fed symbols are streamed.
    assert broker.ws_forwarded == ["QQQ", "SPY"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("label", "now", "core_ts", "age"),
    [
        # The stream never delivered and the rings hold nothing.
        ("no core bar at all, 11:00 ET", RTH_NOW, None, None),
        # 9:45 ET, only yesterday's bars: measured from the open (15 min).
        (
            "only yesterday's bars, 9:45 ET",
            datetime(2026, 9, 15, 13, 45, tzinfo=UTC),
            YESTERDAY_LAST_BAR,
            15 * 60,
        ),
    ],
)
async def test_no_core_bar_since_the_open_reads_amber(
    monkeypatch, label, now, core_ts, age
):
    """No core bar at all (or none since the open, 15 minutes in), with
    the REST stamp 20 s old. Now: amber `feed_degraded`, every core symbol
    stale. Round 18: green. (P.101 review 20 — the reasons also name the
    stream: `websocket_bars_stopped`.)"""
    broker = AlpacaClient(last_real_bar_ts=now - timedelta(seconds=20))
    md = await _md(
        broker,
        core={"SPY": core_ts, "QQQ": core_ts, "IWM": core_ts},
        poll_only={"RGTI": now - timedelta(minutes=5)},
    )
    body = await _summary_at(monkeypatch, now, md, broker)
    assert body["overall"] == "amber", label
    assert body["reasons"] == ["feed_degraded", "websocket_bars_stopped"]
    assert body["most_recent_bar_age_s"] == 20
    assert body["core_bar_age_s"] == age
    assert body["core_symbols_stale"] == 3
    assert body["core_symbols"] == 3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("label", "now"),
    [
        ("Tuesday 18:30 ET", datetime(2026, 9, 15, 22, 30, tzinfo=UTC)),
        ("Saturday 11:00 ET", datetime(2026, 9, 19, 15, 0, tzinfo=UTC)),
    ],
)
async def test_off_hours_frozen_core_bars_are_not_amber(monkeypatch, label, now):
    """control — outside RTH no bar is expected: core bars hours old (and
    an old REST stamp) read green, not degraded. Passes on both (the
    pre-round-19 feed check was RTH-gated too)."""
    broker = AlpacaClient(last_real_bar_ts=datetime(2026, 9, 15, 20, 0, tzinfo=UTC))
    md = await _md(
        broker,
        core={"SPY": datetime(2026, 9, 15, 19, 55, tzinfo=UTC)},
        poll_only={"RGTI": datetime(2026, 9, 15, 19, 55, tzinfo=UTC)},
    )
    body = await _summary_at(monkeypatch, now, md, broker)
    assert body["overall"] == "green", label
    assert body["reasons"] == []
    assert body["feed_degraded"] is False


@pytest.mark.asyncio
async def test_the_first_ten_minutes_after_the_open_are_not_amber(monkeypatch):
    """control — 9:36 ET with only yesterday's core bars: measured from the
    open (6 minutes), not from yesterday's close. Green on both (the
    pre-round-19 code never read the core rings)."""
    now = datetime(2026, 9, 15, 13, 36, tzinfo=UTC)
    broker = AlpacaClient(last_real_bar_ts=now - timedelta(seconds=40))
    md = await _md(
        broker,
        core={"SPY": YESTERDAY_LAST_BAR, "QQQ": YESTERDAY_LAST_BAR},
        poll_only={"RGTI": now - timedelta(minutes=5)},
    )
    body = await _summary_at(monkeypatch, now, md, broker)
    assert body["overall"] == "green"
    assert body["reasons"] == []
    assert body["feed_degraded"] is False


@pytest.mark.asyncio
async def test_one_thin_core_symbol_among_fresh_ones_is_counted_not_amber(monkeypatch):
    """control (new keys) — IWM's last bar ended 40 minutes ago while SPY's
    ended 2 minutes ago: the stream is alive, the summary stays green and
    counts one stale core symbol. The pre-round-19 code is green as well;
    it fails there only on the new `core_*` keys."""
    now = RTH_NOW
    broker = AlpacaClient(last_real_bar_ts=now - timedelta(seconds=30))
    md = await _md(
        broker,
        core={"SPY": now - timedelta(minutes=7), "IWM": now - timedelta(minutes=45)},
        poll_only={"RGTI": None},
    )
    body = await _summary_at(monkeypatch, now, md, broker)
    assert body["overall"] == "green"
    assert body["feed_degraded"] is False
    assert body["core_bar_age_s"] == 120
    assert body["core_symbols_stale"] == 1
    assert body["core_symbols"] == 2


@pytest.mark.asyncio
async def test_a_demo_broker_is_not_read_through_the_core_rings(monkeypatch):
    """control — DEMO's broker (not an AlpacaClient) keeps its own feed
    state machine: frozen core rings in RTH do not turn it amber. Green on
    both."""
    now = RTH_NOW
    broker = DemoBroker(last_real_bar_ts=now - timedelta(seconds=30))
    md = await _md(
        broker,
        core={"SPY": now - timedelta(minutes=45)},
        poll_only={},
    )
    body = await _summary_at(monkeypatch, now, md, broker)
    assert body["overall"] == "green"
    assert body["feed_degraded"] is False


@pytest.mark.asyncio
async def test_ws_bar_ages_reads_only_websocket_fed_symbols():
    """control (new names: `ws_bound_symbols` / `ws_bar_ages` /
    `stale_ws_symbols`) — seconds since each websocket-fed symbol's last
    5-min bar ENDED, None with no bar; the poll-only RGTI is not listed."""
    now = RTH_NOW
    broker = AlpacaClient()
    md = await _md(
        broker,
        core={
            "SPY": now - timedelta(minutes=8),   # ended 3 min ago
            "QQQ": now - timedelta(minutes=25),  # ended 20 min ago
            "IWM": None,
        },
        poll_only={"RGTI": now - timedelta(hours=3)},
    )
    assert md.ws_bound_symbols() == ["IWM", "QQQ", "SPY"]
    assert md.ws_bar_ages(now) == {"IWM": None, "QQQ": 1200.0, "SPY": 180.0}
    assert md.stale_ws_symbols(max_age_s=600, now=now) == ["IWM", "QQQ"]
    assert md.stale_ws_symbols(max_age_s=1500, now=now) == ["IWM"]


@pytest.mark.asyncio
async def test_ws_bar_ages_measures_from_since_when_later_and_never_negative():
    """control (new names) — `since` (today's open) later than the bar's
    end is the reference; a bar still forming reads 0, never negative."""
    now = RTH_NOW
    broker = AlpacaClient()
    md = await _md(
        broker,
        core={"SPY": YESTERDAY_LAST_BAR, "QQQ": None},
        poll_only={},
    )
    md.rings.push_5m(_bar("QQQ", now - timedelta(minutes=30)))
    ages = md.ws_bar_ages(now, since=now - timedelta(minutes=10))
    # Both bars ended before `since` (SPY yesterday, QQQ 25 min ago): both
    # are measured from `since`.
    assert ages == {"QQQ": 600.0, "SPY": 600.0}
    ages = md.ws_bar_ages(now, since=now - timedelta(hours=2))
    assert ages == {"QQQ": 1500.0, "SPY": 7200.0}
    # A bar that has not ended yet reads 0, not negative.
    md.rings.push_5m(_bar("QQQ", now - timedelta(minutes=2)))
    assert md.ws_bar_ages(now)["QQQ"] == 0.0
    assert md.stale_ws_symbols(
        max_age_s=600, now=now, since=now - timedelta(minutes=5)
    ) == []


# ───────────────────────── 2. reconciler heartbeat ─────────────────────────


class _Heartbeats:
    """Records what the reconciler tells the heartbeat repo."""

    def __init__(self):
        self.bumps: list[tuple[str, int, str | None]] = []
        self.spawned: list[str] = []
        self.stopped: list[str] = []

    async def bump(self, name, *, expected_interval_s=0, last_error=None, keep_error=False):
        self.bumps.append((name, expected_interval_s, last_error))

    def note_spawned(self, *names):
        self.spawned.extend(names)

    def note_stopped(self, *names):
        self.stopped.extend(names)


class _ReconBroker:
    """The Reconciler's broker surface; each read can be made to fail."""

    def __init__(self, *, orders_err: Exception | None = None,
                 positions_err: Exception | None = None):
        self.orders_err = orders_err
        self.positions_err = positions_err
        self.order_calls = 0

    async def list_orders(self, **_kw):
        self.order_calls += 1
        if self.orders_err is not None:
            raise self.orders_err
        return []

    async def list_positions(self):
        if self.positions_err is not None:
            raise self.positions_err
        return []

    async def get_quote(self, symbol):
        return None


def _reconciler(broker, *, trades=None, interval: float = 30.0, hb=None, audit=None) -> Reconciler:
    rec = Reconciler(
        alpaca=broker, trades=trades, interval_seconds=interval, audit_logger=audit
    )
    # The attribute the constructor's `heartbeat_repo` kwarg fills (pinned
    # by the kwarg control below).
    rec.heartbeat_repo = hb
    return rec


async def _wait_for(pred, timeout: float = 2.0) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not pred():
        if loop.time() > deadline:
            return False
        await asyncio.sleep(0.01)
    return True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("label", "broker_kw", "err"),
    [
        ("list_orders fails", {"orders_err": RuntimeError("alpaca 503 on orders")}, "alpaca 503 on orders"),
        ("list_positions fails", {"positions_err": RuntimeError("alpaca 504 on positions")}, "alpaca 504 on positions"),
        ("an error with no message", {"orders_err": TimeoutError()}, "TimeoutError"),
    ],
)
async def test_a_failed_pass_beats_the_reconciler_heartbeat_with_its_error(label, broker_kw, err):
    """A pass whose broker read failed still beats `reconciler` (the loop
    is alive) and says why: last_error is the read's error. Round 18: no
    beat at all."""
    hb = _Heartbeats()
    rec = _reconciler(_ReconBroker(**broker_kw), hb=hb)
    await rec.start()
    try:
        assert await _wait_for(lambda: hb.bumps), f"{label}: no reconciler heartbeat"
    finally:
        await rec.stop()
    assert hb.bumps[0] == ("reconciler", 120, err)


@pytest.mark.asyncio
@pytest.mark.parametrize(("interval", "expected"), [(0.05, 120), (30.0, 120), (300.0, 300)])
async def test_the_expected_interval_is_the_pass_interval_but_never_under_120_s(interval, expected):
    """expected_interval_s = max(120, interval): a slow pass (a 504 storm
    holds a read ~90 s) is not a dead reconciler. Round 18: no beat."""
    hb = _Heartbeats()
    rec = _reconciler(
        _ReconBroker(orders_err=RuntimeError("down")), hb=hb, interval=interval
    )
    await rec.start()
    try:
        assert await _wait_for(lambda: hb.bumps), "no reconciler heartbeat"
    finally:
        await rec.stop()
    assert {b[:2] for b in hb.bumps} == {("reconciler", expected)}


@pytest.mark.asyncio
async def test_a_clean_pass_after_a_failed_one_clears_the_heartbeat_error(db):
    """The error rides only while the reads fail: the next clean pass beats
    with last_error None. Round 18: no beats."""
    hb = _Heartbeats()
    broker = _ReconBroker(orders_err=RuntimeError("alpaca 500"))
    rec = _reconciler(broker, trades=TradesRepo(db), hb=hb, interval=0.05)
    await rec.start()
    try:
        assert await _wait_for(lambda: hb.bumps), "no reconciler heartbeat"
        broker.orders_err = None
        assert await _wait_for(lambda: any(b[2] is None for b in hb.bumps)), hb.bumps
    finally:
        await rec.stop()
    assert hb.bumps[0] == ("reconciler", 120, "alpaca 500")
    first_clean = next(i for i, b in enumerate(hb.bumps) if b[2] is None)
    assert all(b == ("reconciler", 120, None) for b in hb.bumps[first_clean:])
    assert rec.last_pass_error is None
    assert rec.last_pass_ok_at is not None


@pytest.mark.asyncio
async def test_start_registers_the_reconciler_and_stop_unregisters_it():
    """start(): note_spawned("reconciler") and a task named "reconciler"
    (the wiring check and a task dump find it); stop(): note_stopped
    ("reconciler"), so a reconciler stopped on purpose (a switch to DEMO)
    is not a dead loop. Round 18: neither, and the task had a default
    name."""
    hb = _Heartbeats()
    rec = _reconciler(_ReconBroker(orders_err=RuntimeError("down")), hb=hb)
    await rec.start()
    try:
        assert rec._task is not None
        assert rec._task.get_name() == "reconciler"
        assert hb.spawned == ["reconciler"]
        assert hb.stopped == []
    finally:
        await rec.stop()
    assert hb.stopped == ["reconciler"]
    assert hb.spawned == ["reconciler"]


class _MemEngineState:
    def __init__(self):
        self.rows: dict = {}

    async def get(self, key):
        return self.rows.get(key)

    async def set(self, key, value):
        self.rows[key] = value


@pytest.mark.asyncio
async def test_the_heartbeat_row_reads_a_live_safety_loop_with_its_error_then_not_running_after_stop():
    """Through the real HeartbeatRepo: after a failed pass the `reconciler`
    row is alive, a safety loop, spawned by this process, expected every
    120 s and carrying the pass's error; after stop() (another loop still
    registered) it reads spawned=False — the dead-loop check skips it.
    Round 18: no row."""
    hb = HeartbeatRepo(_MemEngineState())
    rec = _reconciler(_ReconBroker(orders_err=RuntimeError("alpaca 503")), hb=hb)
    await rec.start()
    try:
        assert await _wait_for(lambda: bool((hb._cache or {}).get("reconciler"))), (
            "no reconciler heartbeat row"
        )
        row = await hb.get("reconciler")
        assert row is not None
        assert row.alive is True
        assert row.expected_interval_s == 120
        assert row.last_error == "alpaca 503"
        assert row.safety is True
        assert row.spawned is True
        hb.note_spawned("breaker_loop")
    finally:
        await rec.stop()
    row = await hb.get("reconciler")
    assert row.spawned is False


def test_the_constructor_kwarg_is_the_attribute_the_loop_reads():
    """control (new kwarg `heartbeat_repo`) — the lifespan passes the repo
    to the constructor; it lands on the attribute the tests above set, and
    defaults to None (no beats)."""
    hb = _Heartbeats()
    rec = Reconciler(alpaca=_ReconBroker(), trades=None, heartbeat_repo=hb)
    assert rec.heartbeat_repo is hb
    assert Reconciler(alpaca=_ReconBroker(), trades=None).heartbeat_repo is None


# ───────────────────────── 3. incident self-heal ─────────────────────────


class _Sink:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []

    async def critical_action(self, action, payload):
        self.calls.append((action, dict(payload or {})))


class _Audit:
    """An audit logger that forwards each row to the critical-audit hook,
    as the real one's alert_hook does."""

    def __init__(self, hook=None):
        self.rows: list[tuple[str, dict]] = []
        self.hook = hook

    async def record(self, *, action, user="system", payload=None, **_kw):
        self.rows.append((action, dict(payload or {})))
        if self.hook is not None:
            await self.hook(action, dict(payload or {}))


def _fanout(repo):
    state = SimpleNamespace(open_incidents=None)
    sink = _Sink()
    hook = make_critical_audit_fanout(state=state, incident_repo=repo, alert_sink=sink)
    return hook, state, sink


async def _by_fingerprint(repo) -> dict[str, tuple[str, str]]:
    return {
        r.fingerprint: (r.severity, r.status) for r in await repo.list_recent()
    }


@pytest.mark.asyncio
async def test_reconciler_recovery_is_audited_once_and_closes_its_degraded_incident(db):
    """Ten failed passes audit RECONCILER_DEGRADED (a critical incident +
    an alert); the next clean pass audits RECONCILER_RECOVERED
    {after_errors: 10}, which resolves that incident; a further clean pass
    audits nothing. Round 18 only logged the recovery: the incident stayed
    open forever."""
    repo = IncidentRepo(db)
    hook, state, sink = _fanout(repo)
    audit = _Audit(hook)
    broker = _ReconBroker(orders_err=RuntimeError("alpaca 503"))
    rec = _reconciler(broker, trades=TradesRepo(db), audit=audit)
    for _ in range(10):
        await rec.run_once()
    assert [a for a, _ in audit.rows] == ["RECONCILER_DEGRADED"]
    assert await _by_fingerprint(repo) == {"RECONCILER_DEGRADED": ("CRITICAL", "OPEN")}
    assert [a for a, _ in sink.calls] == ["RECONCILER_DEGRADED"]

    broker.orders_err = None
    out = await rec.run_once()
    assert out["errors"] == 0
    assert audit.rows[1:] == [("RECONCILER_RECOVERED", {"after_errors": 10})]
    assert await _by_fingerprint(repo) == {"RECONCILER_DEGRADED": ("CRITICAL", "RESOLVED")}
    (inc,) = await repo.list_recent()
    assert inc.resolved_by == "auto"
    assert inc.resolution_note == "auto-resolved by RECONCILER_RECOVERED"
    assert state.open_incidents == 0
    # The recovery is not an alert.
    assert [a for a, _ in sink.calls] == ["RECONCILER_DEGRADED"]

    await rec.run_once()
    assert [a for a, _ in audit.rows] == ["RECONCILER_DEGRADED", "RECONCILER_RECOVERED"]


@pytest.mark.asyncio
async def test_reconciler_recovered_resolves_an_open_reconciler_degraded(db):
    """Through the fan-out alone: RECONCILER_RECOVERED is paired with
    RECONCILER_DEGRADED. Round 18: not a recovery action, the incident
    stayed OPEN."""
    repo = IncidentRepo(db)
    hook, state, _sink = _fanout(repo)
    await hook("RECONCILER_DEGRADED", {"consecutive_errors": 10, "last_error": "503"})
    assert state.open_incidents == 1
    await hook("RECONCILER_RECOVERED", {"after_errors": 12})
    assert await _by_fingerprint(repo) == {"RECONCILER_DEGRADED": ("CRITICAL", "RESOLVED")}
    assert state.open_incidents == 0
    assert await repo.open_count() == 0


@pytest.mark.asyncio
async def test_a_dead_safety_loop_opens_a_critical_incident_per_loop_and_its_recovery_closes_only_its_own(db):
    """LOOP_HEARTBEAT_DEAD for breaker_loop and for reconciler: one
    CRITICAL incident each (fingerprinted by `key`) and an alert each.
    LOOP_HEARTBEAT_RECOVERED key=breaker_loop resolves the breaker's only;
    the reconciler's stays OPEN until its own recovery. Round 18: the dead
    heartbeat was not critical, so no incident and no alert at all."""
    repo = IncidentRepo(db)
    hook, state, sink = _fanout(repo)
    for loop in ("breaker_loop", "reconciler"):
        await hook(
            "LOOP_HEARTBEAT_DEAD",
            {"key": loop, "loop": loop, "age_s": 900, "expected_interval_s": 60},
        )
    assert await _by_fingerprint(repo) == {
        "LOOP_HEARTBEAT_DEAD:key=breaker_loop": ("CRITICAL", "OPEN"),
        "LOOP_HEARTBEAT_DEAD:key=reconciler": ("CRITICAL", "OPEN"),
    }
    assert [(a, p["key"]) for a, p in sink.calls] == [
        ("LOOP_HEARTBEAT_DEAD", "breaker_loop"),
        ("LOOP_HEARTBEAT_DEAD", "reconciler"),
    ]
    assert state.open_incidents == 2

    await hook("LOOP_HEARTBEAT_RECOVERED", {"key": "breaker_loop", "loop": "breaker_loop"})
    assert await _by_fingerprint(repo) == {
        "LOOP_HEARTBEAT_DEAD:key=breaker_loop": ("CRITICAL", "RESOLVED"),
        "LOOP_HEARTBEAT_DEAD:key=reconciler": ("CRITICAL", "OPEN"),
    }
    assert state.open_incidents == 1
    assert len(sink.calls) == 2  # a recovery is not an alert

    await hook("LOOP_HEARTBEAT_RECOVERED", {"key": "reconciler", "loop": "reconciler"})
    assert await _by_fingerprint(repo) == {
        "LOOP_HEARTBEAT_DEAD:key=breaker_loop": ("CRITICAL", "RESOLVED"),
        "LOOP_HEARTBEAT_DEAD:key=reconciler": ("CRITICAL", "RESOLVED"),
    }
    assert state.open_incidents == 0


@pytest.mark.asyncio
async def test_a_keyed_recovery_closes_only_its_own_strategy_incident(db):
    """STRATEGY_TICK_RECOVERED {strategy_id: ORB} (the orchestrator's real
    payload) resolves ORB's STRATEGY_TICK_STALLED only; VWAP's stays OPEN.
    Round 18 resolved every STRATEGY_TICK_STALLED variant on any strategy's
    recovery."""
    repo = IncidentRepo(db)
    hook, state, _sink = _fanout(repo)
    for sid in ("ORB", "VWAP"):
        await hook("STRATEGY_TICK_STALLED", {"strategy_id": sid, "timeout_s": 30})
    await hook("STRATEGY_TICK_RECOVERED", {"strategy_id": "ORB"})
    assert await _by_fingerprint(repo) == {
        "STRATEGY_TICK_STALLED:strategy_id=ORB": ("CRITICAL", "RESOLVED"),
        "STRATEGY_TICK_STALLED:strategy_id=VWAP": ("CRITICAL", "OPEN"),
    }
    assert state.open_incidents == 1


@pytest.mark.asyncio
async def test_a_keyless_recovery_still_closes_every_variant(db):
    """control — a recovery whose payload carries no fingerprint key
    (DATA_FEED_RECOVERED's, RECONCILER_RECOVERED's) resolves every open
    variant of its pair, as before. Passes on both."""
    repo = IncidentRepo(db)
    hook, state, _sink = _fanout(repo)
    for sid in ("ORB", "VWAP"):
        await hook("STRATEGY_TICK_STALLED", {"strategy_id": sid})
    await hook("STRATEGY_TICK_RECOVERED", {"note": "all ticking"})
    assert await _by_fingerprint(repo) == {
        "STRATEGY_TICK_STALLED:strategy_id=ORB": ("CRITICAL", "RESOLVED"),
        "STRATEGY_TICK_STALLED:strategy_id=VWAP": ("CRITICAL", "RESOLVED"),
    }
    assert state.open_incidents == 0


def test_loop_heartbeat_dead_is_a_critical_audit_action():
    """LOOP_HEARTBEAT_DEAD is in `_CRITICAL_EXACT` (in every mode; context
    only escalates); its recovery is not critical. Round 18: not
    critical."""
    assert is_critical_audit_action("LOOP_HEARTBEAT_DEAD") is True
    assert is_critical_audit_action("loop_heartbeat_dead") is True
    for mode in ("DEMO", "PAPER", "LIVE"):
        assert is_critical_in_context("LOOP_HEARTBEAT_DEAD", mode=mode, in_rth=False) is True
    assert is_critical_audit_action("LOOP_HEARTBEAT_RECOVERED") is False


@pytest.mark.asyncio
async def test_a_dead_loop_audit_in_the_last_hour_turns_the_summary_red():
    """The summary's critical count (the inline scan before the audit cache
    is ready) counts LOOP_HEARTBEAT_DEAD: red, `critical_events_1h_1`.
    Round 18: not counted, not red."""
    now = datetime.now(UTC)
    row = SimpleNamespace(
        action="LOOP_HEARTBEAT_DEAD", ts=(now - timedelta(minutes=5)).replace(tzinfo=None)
    )
    state = _summary_state(None, None)
    state.audit_cache_ready = False
    state.audit_repo = SimpleNamespace(recent=AsyncMock(return_value=[row]))
    state.trades_repo = SimpleNamespace(list_recent_unified=AsyncMock(return_value=[]))
    body = await build_health_summary(state)
    assert body["critical_1h"] == 1
    assert body["overall"] == "red"
    assert "critical_events_1h_1" in body["reasons"]


def _sweep_state(repo, *, ok_at, err=None, audit=None):
    rec = None if ok_at is False else SimpleNamespace(
        last_pass_ok_at=ok_at, last_pass_error=err
    )
    return SimpleNamespace(
        incident_repo=repo, trades_repo=None, reconciler=rec, audit_logger=audit,
        open_incidents=None,
    )


@pytest.mark.asyncio
async def test_the_sweep_closes_reconciler_degraded_once_a_clean_pass_follows_it(db):
    """RECONCILER_DEGRADED last seen 10 minutes ago; the reconciler read the
    broker cleanly 1 minute ago (its recovery audit lived in memory and was
    lost to a restart): the self-heal sweep resolves it and audits
    INCIDENT_AUTO_RESOLVED. Round 18's sweep never read the reconciler."""
    repo = IncidentRepo(db)
    now = datetime.now(UTC)
    await repo.upsert_occurrence(
        action="RECONCILER_DEGRADED", payload={"consecutive_errors": 10},
        ts=now - timedelta(minutes=10),
    )
    audit = _Audit()
    state = _sweep_state(
        repo, ok_at=(now - timedelta(minutes=1)).replace(tzinfo=None), audit=audit
    )
    assert await sweep_self_healed(state) == 1
    (inc,) = await repo.list_recent()
    assert inc.status == "RESOLVED"
    assert inc.resolved_by == "auto"
    assert inc.resolution_note == (
        "auto-resolved: the reconciler read the broker cleanly since"
    )
    assert [a for a, _ in audit.rows] == ["INCIDENT_AUTO_RESOLVED"]
    assert audit.rows[0][1]["incident_action"] == "RECONCILER_DEGRADED"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("label", "ok_min_ago", "err"),
    [
        ("the clean pass came before the incident", 20, None),
        ("the last pass failed", 1, "alpaca 503"),
        ("no clean pass yet", None, None),
        ("no reconciler", False, None),
    ],
)
async def test_the_sweep_keeps_reconciler_degraded_open_without_a_later_clean_pass(
    db, label, ok_min_ago, err
):
    """control — no clean broker read after the incident: it stays OPEN.
    Passes on both (round 18's sweep never resolved it)."""
    repo = IncidentRepo(db)
    now = datetime.now(UTC)
    await repo.upsert_occurrence(
        action="RECONCILER_DEGRADED", payload={}, ts=now - timedelta(minutes=10)
    )
    if ok_min_ago is False:
        ok_at = False
    elif ok_min_ago is None:
        ok_at = None
    else:
        ok_at = (now - timedelta(minutes=ok_min_ago)).replace(tzinfo=None)
    state = _sweep_state(repo, ok_at=ok_at, err=err)
    assert await sweep_self_healed(state) == 0, label
    (inc,) = await repo.list_recent()
    assert inc.status == "OPEN"


# ───────────────────────── 4. aggregator poll + backfill ─────────────────────────


class _PollBroker:
    def __init__(self):
        self.bar_calls: list[list[str]] = []
        self.fail: Exception | None = None
        self.result: dict[str, list[Bar]] = {}

    def on_bar(self, cb) -> None:
        pass

    async def bars(self, symbols, *, timeframe="5Min", start=None, end=None):
        self.bar_calls.append(sorted(symbols))
        if self.fail is not None:
            raise self.fail
        return {s: list(self.result.get(s, [])) for s in symbols}

    async def update_bar_subscriptions(self, symbols) -> None:
        pass


async def _poll_md():
    broker = _PollBroker()
    md = MarketData(alpaca=broker, yfinance=SimpleNamespace(), flexis=SimpleNamespace())
    md.mark_poll_only({"RGTI"})
    await md.update_subscriptions(["SPY", "RGTI"])
    return md, broker


@pytest.mark.asyncio
async def test_the_poll_records_its_failure_and_clears_it_on_success():
    """control (new names `last_poll_error` / `last_poll_ok_at`) — the poll
    never raises, so its loop reads the outcome here: a failed REST call
    sets the error (and no ok time); the next good call clears it and
    stamps the ok time."""
    md, broker = await _poll_md()
    assert (md.last_poll_error, md.last_poll_ok_at) == (None, None)
    broker.fail = RuntimeError("alpaca 429 too many requests")
    assert await md.poll_overflow_bars() == 0
    assert md.last_poll_error == "alpaca 429 too many requests"
    assert md.last_poll_ok_at is None

    broker.fail = None
    broker.result = {"RGTI": [_bar("RGTI", datetime.now(UTC) - timedelta(minutes=5))]}
    before = datetime.now(UTC)
    assert await md.poll_overflow_bars() == 1
    after = datetime.now(UTC)
    assert md.last_poll_error is None
    assert before <= md.last_poll_ok_at <= after
    assert broker.bar_calls == [["RGTI"], ["RGTI"]]

    broker.fail = RuntimeError("x" * 500)
    await md.poll_overflow_bars()
    assert md.last_poll_error == "x" * 200
    # The ok time is the last GOOD poll's.
    assert before <= md.last_poll_ok_at <= after


@pytest.mark.asyncio
async def test_a_poll_error_without_a_message_names_its_type():
    """control (new name) — an exception with an empty message still
    reads as an error."""
    md, broker = await _poll_md()
    broker.fail = TimeoutError()
    await md.poll_overflow_bars()
    assert md.last_poll_error == "TimeoutError"


@pytest.mark.asyncio
async def test_the_poll_fetches_stale_websocket_symbols_in_the_same_call():
    """control (new kwarg `extra`) — websocket-fed symbols whose stream bars
    stopped ride the poll-only symbols' one REST call and land in their
    rings."""
    md, broker = await _poll_md()
    ts = datetime.now(UTC) - timedelta(minutes=5)
    broker.result = {"SPY": [_bar("SPY", ts, 500.0)]}
    assert await md.poll_overflow_bars(extra=["SPY"]) == 1
    assert broker.bar_calls == [["RGTI", "SPY"]]
    assert md.rings.get("SPY").last("5Min").close == 500.0


class _YF:
    def __init__(self, rows: dict[str, list[dict]]):
        self.rows = rows
        self.calls: list[list[str]] = []

    async def daily(self, symbols, *, lookback_days=10):
        self.calls.append(sorted(symbols))
        return {s: list(self.rows.get(s, [])) for s in symbols}


class _NullBroker:
    def on_bar(self, cb) -> None:
        pass


def _daily_bar(sym: str, ts: datetime, close: float) -> Bar:
    return Bar(
        symbol=sym, timeframe="1Day", ts=ts,
        open=close, high=close, low=close, close=close, volume=1_000,
    )


def _yf_row(ts: datetime, close: float) -> dict:
    return {"ts": ts, "open": close, "high": close, "low": close, "close": close, "volume": 1_000}


_D1 = datetime(2026, 9, 14, 20, 0, tzinfo=UTC)
_D30 = datetime(2026, 8, 14, 20, 0, tzinfo=UTC)


def _backfill_md(monkeypatch, yf: _YF, alpaca_rows: dict[str, list[Bar]]) -> MarketData:
    md = MarketData(alpaca=_NullBroker(), yfinance=yf, flexis=SimpleNamespace())

    async def _daily(symbols, *, lookback_days=30):
        return {s: list(v) for s, v in alpaca_rows.items() if s in symbols}

    monkeypatch.setattr(md, "daily", _daily)
    return md


def _stats(md) -> dict:
    stats = dict(md.last_backfill)
    at = datetime.fromisoformat(stats.pop("at"))
    assert abs((datetime.now(UTC) - at).total_seconds()) < 60
    return stats


@pytest.mark.asyncio
async def test_the_backfill_rescues_a_symbol_only_an_earlier_run_cached(monkeypatch):
    """OLDCO's cache entry is a month old (an earlier run's); Alpaca returns
    nothing for it this run. It now gets the per-symbol yfinance rescue and
    its fresh bars replace the stale entry; `last_backfill` counts both
    symbols refreshed. Round 18 counted the stale entry as cached and never
    tried the rescue."""
    yf = _YF({"OLDCO": [_yf_row(_D1, 6.0)]})
    md = _backfill_md(monkeypatch, yf, {"AAPL": [_daily_bar("AAPL", _D1, 250.0)]})
    md._daily_cache_by_symbol["OLDCO"] = [_daily_bar("OLDCO", _D30, 5.0)]
    assert await md.backfill_daily_cache(["AAPL", "OLDCO"], lookback_days=10) == 2
    assert yf.calls == [["OLDCO"]]
    assert [(b.ts, b.close) for b in md._daily_cache_by_symbol["OLDCO"]] == [(_D1, 6.0)]
    assert md.daily_unavailable == set()
    assert _stats(md) == {
        "requested": 2, "refreshed": 2, "cached": 2, "not_refreshed": [],
    }


@pytest.mark.asyncio
async def test_the_backfill_counts_what_this_run_refreshed_apart_from_what_is_cached(monkeypatch):
    """The rescue finds nothing for OLDCO either: its stale entry is kept
    (still cached, not flagged unavailable, the returned count includes
    it), and `last_backfill` says it was not refreshed this run (the daily
    cache loop reports that). Round 18 never tried to refresh it."""
    yf = _YF({})
    md = _backfill_md(monkeypatch, yf, {"AAPL": [_daily_bar("AAPL", _D1, 250.0)]})
    stale = [_daily_bar("OLDCO", _D30, 5.0)]
    md._daily_cache_by_symbol["OLDCO"] = stale
    assert await md.backfill_daily_cache(["AAPL", "OLDCO", "AAPL"], lookback_days=10) == 2
    assert yf.calls == [["OLDCO"]]
    assert md._daily_cache_by_symbol["OLDCO"] == stale
    assert md.daily_unavailable == set()
    assert _stats(md) == {
        "requested": 2, "refreshed": 1, "cached": 2, "not_refreshed": ["OLDCO"],
    }
