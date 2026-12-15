"""P.101 review 9 — the reconciler's saved liquidation ids, round three (H2).

(a) Direction 2 closed an OPEN row whose position went flat while the saved
    ids were unread. This install's own close from before the restart (known
    only from the saved ids) could not be recognised, so the row was booked
    CLOSED RECONCILED_EXTERNAL from a quote (or with no price), and the
    conditional close means no later pass corrects it. The orphan close now
    waits for a pass that can read the ids, for at most
    LIQ_IDS_UNREAD_PASSES failed reads in a row; after that it books as
    before, so a realized loss is not kept out of the daily-loss breaker.
(b) The in-memory mirror of the saved list moved BEFORE the write, so one
    failed write marked the new ids saved and they were never written. The
    mirror now moves only after a successful write; a failed one is retried.
(c) While the ids stay unread the only signal was a per-pass log warning.
    From the LIQ_IDS_UNREAD_PASSES-th failed read, RECONCILER_LIQ_IDS_UNREADABLE
    is audited once per ET day (a warning, not critical), and stop() makes a
    bounded, never-raising last attempt to save ids no pass could save,
    appending to a freshly read list.

ET-day tests pin only the reconciler's America/New_York `now()` (the day it
audits under), never the wall clock the rest of the pass reads.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import app.modules.executor.reconciler as rec_mod
import pytest
from app.db.repos.engine_state_repo import EngineStateRepo
from app.db.repos.trades_repo import TradesRepo
from app.modules.executor.reconciler import Reconciler

from tests.unit.test_p501_review6_reconciler import (
    _E13,
    _AuditRec,
    _Broker,
    _OnClose,
    _open_entered_row,
    _order,
)
from tests.unit.test_p501_review8_reconciler import KEY, _rec

#: The bound the design and the changelog name ("at most 3 failed reads").
_N = getattr(Reconciler, "LIQ_IDS_UNREAD_PASSES", 3)
_AUDIT = "RECONCILER_LIQ_IDS_UNREADABLE"


# ───────────────────────────── fakes ─────────────────────────────


class _Store:
    """The real engine_state repo. Reads / writes of KEY raise while
    `read_fails` / `write_fails` > 0 (None = forever); both are counted."""

    def __init__(self, repo, *, read_fails=0, write_fails=0):
        self.repo = repo
        self.read_fails = read_fails
        self.write_fails = write_fails
        self.gets = 0
        self.sets = 0

    @staticmethod
    def _trip(n):
        if n is None:
            return True, None
        if n > 0:
            return True, n - 1
        return False, n

    async def get(self, key):
        if key == KEY:
            self.gets += 1
            fail, self.read_fails = self._trip(self.read_fails)
            if fail:
                raise RuntimeError("database is locked")
        return await self.repo.get(key)

    async def set(self, key, value):
        if key == KEY:
            self.sets += 1
            fail, self.write_fails = self._trip(self.write_fails)
            if fail:
                raise RuntimeError("database is locked")
        await self.repo.set(key, value)


async def _store(db, ids, **kw):
    repo = EngineStateRepo(db)
    if ids is not None:
        await repo.set(KEY, list(ids))
    return repo, _Store(repo, **kw)


def _log_at(level):
    def rec(self, event, *_a, **kw):
        self.records.append((level, event, kw))
    return rec


class _LogSpy:
    def __init__(self):
        self.records: list[tuple[str, str, dict]] = []

    info = _log_at("info")
    warning = _log_at("warning")
    error = _log_at("error")
    debug = _log_at("debug")
    exception = _log_at("exception")
    critical = _log_at("critical")

    def of(self, event):
        return [(lvl, kw) for lvl, e, kw in self.records if e == event]


@pytest.fixture
def rec_log(monkeypatch):
    spy = _LogSpy()
    monkeypatch.setattr(rec_mod, "log", spy)
    return spy


_REAL_DT = datetime


class _DtMeta(type):
    # Real datetimes stay instances of the patched name (the module's
    # isinstance(..., datetime) checks must not change).
    def __instancecheck__(cls, obj):
        return isinstance(obj, _REAL_DT)

    def __subclasscheck__(cls, sub):
        return issubclass(sub, _REAL_DT)


@pytest.fixture
def et_now(monkeypatch):
    """Pin the America/New_York `now()` the reconciler takes its audit day
    from; every other now() (UTC, naive) stays the real clock. Returns a
    setter taking an aware UTC instant."""

    class _Dt(_REAL_DT, metaclass=_DtMeta):
        instant: _REAL_DT | None = None

        @classmethod
        def now(cls, tz=None):
            if (cls.instant is not None and tz is not None
                    and getattr(tz, "key", None) == "America/New_York"):
                return cls.instant.astimezone(tz)
            return _REAL_DT.now(tz)

    monkeypatch.setattr(rec_mod, "datetime", _Dt)

    def set_instant(instant):
        _Dt.instant = instant

    # 2026-09-17 12:00 ET — a plain mid-day instant.
    set_instant(_REAL_DT(2026, 9, 17, 16, 0, tzinfo=UTC))
    return set_instant


async def _pass(rec):
    return await asyncio.wait_for(rec.run_once(), timeout=30)


async def _stop(rec):
    await asyncio.wait_for(rec.stop(), timeout=30)


def _fresh_quote(mid):
    return SimpleNamespace(two_sided=True, mid=mid, is_fresh=lambda: True)


def _flat_after_own_close(quote=None, legs=()):
    """Long 10 @ 100 (ord-13). Before the restart this install's own
    close_position 'close-r' sold 10 @ 101; the position is flat and the new
    process's broker client has no liquidation ids."""
    entry = _order("ord-13", filled_at=_E13, legs=legs)
    own_close = _order("close-r", side="SELL", qty=10, price=101.0,
                       filled_at=_E13 + timedelta(hours=2))
    b = _Broker(orders=[entry, own_close], positions=[], liquidation_ids=())
    if quote is not None:
        async def gq(sym):
            return quote
        b.get_quote = gq
    return b


def test_the_bound_is_three_failed_reads():
    """review 9 H2(a)(c) — the changelog's "at most 3 failed reads in a row" is the class constant."""
    assert Reconciler.LIQ_IDS_UNREAD_PASSES == 3
    assert 0 < Reconciler.FINAL_FLUSH_TIMEOUT_S <= 10


# ───────────── (a) Direction 2 waits for the saved ids ─────────────


@pytest.mark.asyncio
async def test_orphan_close_waits_for_the_saved_ids_after_a_failed_read(db):
    """review 9 H2(a) — the failing pass leaves the row OPEN; the next pass books the own close fill 101, pnl +10 (pre-fix: 95 / -50 from the quote, never corrected)."""
    _ex, trades, tid = await _open_entered_row(db)
    _repo, st = await _store(db, ["close-r"], read_fails=1)
    audit = _AuditRec()
    rec = _rec(_flat_after_own_close(_fresh_quote(95.0)), trades, st, audit)
    on_close = _OnClose()
    rec.on_close = on_close

    out1 = await _pass(rec)
    row1 = await trades.get(tid)
    assert out1["external_closed"] == 0
    assert row1.status == "OPEN"
    assert row1.exit_price is None
    assert on_close.rows == []
    assert "RECONCILED_TRADE_CLOSED" not in audit.actions()

    out2 = await _pass(rec)
    row2 = await trades.get(tid)
    assert out2["external_closed"] == 1
    assert row2.status == "CLOSED"
    assert row2.reason == "RECONCILED_EXTERNAL"
    assert row2.exit_price == pytest.approx(101.0)
    assert row2.pnl == pytest.approx(10.0)
    assert [r.id for r in on_close.rows] == [tid]
    assert audit.actions().count("RECONCILED_TRADE_CLOSED") == 1


@pytest.mark.asyncio
async def test_orphan_close_with_no_quote_waits_then_books_the_real_fill(db):
    """review 9 H2(a) — with no quote the failing pass used to book exit None / pnl None for good."""
    _ex, trades, tid = await _open_entered_row(db)
    _repo, st = await _store(db, ["close-r"], read_fails=1)
    rec = _rec(_flat_after_own_close(), trades, st)

    assert (await _pass(rec))["external_closed"] == 0
    assert (await trades.get(tid)).status == "OPEN"
    assert (await _pass(rec))["external_closed"] == 1
    row = await trades.get(tid)
    assert row.status == "CLOSED"
    assert row.exit_price == pytest.approx(101.0)
    assert row.pnl == pytest.approx(10.0)


@pytest.mark.asyncio
async def test_orphan_close_wait_is_bounded(db):
    """review 9 H2(a) — while the read keeps failing the row waits exactly LIQ_IDS_UNREAD_PASSES - 1 passes, then books from the quote as before and the condition is audited in that pass."""
    _ex, trades, tid = await _open_entered_row(db)
    _repo, st = await _store(db, ["close-r"], read_fails=None)
    audit = _AuditRec()
    rec = _rec(_flat_after_own_close(_fresh_quote(95.0)), trades, st, audit)
    on_close = _OnClose()
    rec.on_close = on_close

    for i in range(_N - 1):
        assert (await _pass(rec))["external_closed"] == 0, f"pass {i + 1}"
        assert (await trades.get(tid)).status == "OPEN"
        assert _AUDIT not in audit.actions()
    assert on_close.rows == []

    assert (await _pass(rec))["external_closed"] == 1
    row = await trades.get(tid)
    assert row.status == "CLOSED"
    assert row.reason == "RECONCILED_EXTERNAL"
    assert row.exit_price == pytest.approx(95.0)
    assert row.pnl == pytest.approx(-50.0)
    assert [r.id for r in on_close.rows] == [tid]
    assert audit.actions().count(_AUDIT) == 1
    assert st.gets == _N


@pytest.mark.asyncio
async def test_orphan_close_bound_holds_when_the_audit_sink_fails(db):
    """review 9 H2(a)(c) — an audit logger that raises never aborts a pass: the wait still ends at the bound."""

    class _Boom:
        async def record(self, **_kw):
            raise RuntimeError("audit sink down")

    _ex, trades, tid = await _open_entered_row(db)
    _repo, st = await _store(db, ["close-r"], read_fails=None)
    rec = _rec(_flat_after_own_close(_fresh_quote(95.0)), trades, st, _Boom())

    outs = [(await _pass(rec))["external_closed"] for _ in range(_N)]

    assert outs == [0] * (_N - 1) + [1]
    assert (await trades.get(tid)).status == "CLOSED"


@pytest.mark.asyncio
async def test_healthy_read_books_the_orphan_close_on_the_first_pass(db):
    """review 9 H2(a) control — a readable saved list: pass 1 books the own close 101."""
    _ex, trades, tid = await _open_entered_row(db)
    _repo, st = await _store(db, ["close-r"])
    out = await _pass(_rec(_flat_after_own_close(_fresh_quote(95.0)), trades, st))

    assert out["external_closed"] == 1
    assert (await trades.get(tid)).exit_price == pytest.approx(101.0)


@pytest.mark.asyncio
async def test_no_engine_state_repo_books_the_orphan_close_at_once(db):
    """review 9 H2(a) control — no repo, nothing is unread: pass 1 books from the quote as before."""
    _ex, trades, tid = await _open_entered_row(db)
    rec = Reconciler(alpaca=_flat_after_own_close(_fresh_quote(95.0)),
                     trades=trades, audit_logger=_AuditRec())
    out = await _pass(rec)

    assert out["external_closed"] == 1
    assert (await trades.get(tid)).exit_price == pytest.approx(95.0)


@pytest.mark.asyncio
async def test_bracket_leg_exit_is_not_deferred_while_ids_unread(db):
    """review 9 H2(a) control — a filled bracket leg is the row's own fill: path (c) closes it on the failing pass."""
    _ex, trades, tid = await _open_entered_row(db)
    _repo, st = await _store(db, ["close-r"], read_fails=None)
    stop_leg = _order("leg-sl", side="SELL", qty=10, price=95.0,
                      order_type="stop", filled_at=_E13 + timedelta(hours=1))
    out = await _pass(_rec(_flat_after_own_close(legs=[stop_leg]), trades, st))

    assert out["exits_closed"] == 1
    row = await trades.get(tid)
    assert row.status == "CLOSED"
    assert row.reason == "STOP"
    assert row.exit_price == pytest.approx(95.0)


# ───────────── (b) a failed write is retried ─────────────


@pytest.mark.asyncio
async def test_a_failed_write_is_retried_on_the_next_pass(db):
    """review 9 H2(b) — one failed write: 'new-close' is not marked saved and pass 2 appends it in insertion order (pre-fix: store stays ['zz-old-1'], one set)."""
    repo, st = await _store(db, ["zz-old-1"], write_fails=1)
    rec = _rec(_Broker(liquidation_ids=("new-close",)), TradesRepo(db), st)

    await _pass(rec)
    assert st.sets == 1
    assert await repo.get(KEY) == ["zz-old-1"]
    assert "new-close" not in rec._persisted_liq_ids
    await _pass(rec)
    await _pass(rec)

    assert st.sets == 2
    assert await repo.get(KEY) == ["zz-old-1", "new-close"]
    assert rec._persisted_liq_ids == {"zz-old-1", "new-close"}


@pytest.mark.asyncio
async def test_write_is_retried_each_pass_and_the_id_still_guards_direction_1(db):
    """review 9 H2(b) — while the write keeps failing it is retried every pass, and the in-memory id still keeps the own close out of Direction 1."""
    trades = TradesRepo(db)
    repo, st = await _store(db, ["old-1"], write_fails=None)
    t = datetime.now(UTC) - timedelta(hours=2)
    broker = _Broker(orders=[_order("new-close", side="SELL", price=101.0,
                                    filled_at=t)],
                     liquidation_ids=("new-close",))
    audit = _AuditRec()
    rec = _rec(broker, trades, st, audit)

    outs = [(await _pass(rec))["inserted"] for _ in range(3)]

    assert outs == [0, 0, 0]
    assert st.sets == 3
    assert await repo.get(KEY) == ["old-1"]
    assert await trades.get_by_alpaca_order_id("new-close") is None
    assert "RECONCILED_EXTERNAL_FILL" not in audit.actions()


@pytest.mark.asyncio
async def test_a_restart_after_a_failed_write_still_knows_the_close(db):
    """review 9 H2(b) end to end — process 2's first write fails, its next pass saves the id; process 3 does not book its own close as external (pre-fix: a phantom RECONCILED row)."""
    trades = TradesRepo(db)
    repo, st2 = await _store(db, ["old-1"], write_fails=1)
    rec2 = _rec(_Broker(liquidation_ids=("new-close",)), trades, st2)
    await _pass(rec2)
    await _pass(rec2)

    t = datetime.now(UTC) - timedelta(hours=2)
    b3 = _Broker(orders=[_order("new-close", side="SELL", price=101.0,
                                filled_at=t)], liquidation_ids=())
    audit3 = _AuditRec()
    out3 = await _pass(_rec(b3, trades, repo, audit3))

    assert out3["inserted"] == 0
    assert await trades.get_by_alpaca_order_id("new-close") is None
    assert "RECONCILED_EXTERNAL_FILL" not in audit3.actions()


# ───────────── (c) the once-per-ET-day audit ─────────────


@pytest.mark.asyncio
async def test_unreadable_ids_are_audited_once_per_day_from_the_nth_failed_read(db, et_now, rec_log):
    """review 9 H2(c) — no audit before LIQ_IDS_UNREAD_PASSES failed reads; the Nth writes one RECONCILER_LIQ_IDS_UNREADABLE (error log too) naming the unsaved ids; no repeat the same ET day."""
    _repo, st = await _store(db, ["old-1"], read_fails=None)
    audit = _AuditRec()
    rec = _rec(_Broker(liquidation_ids=("new-close",)), TradesRepo(db), st,
               audit)

    for _ in range(_N - 1):
        await _pass(rec)
    assert _AUDIT not in audit.actions()
    assert rec_log.of("reconciler.liq_ids_unreadable") == []
    await _pass(rec)
    assert audit.actions().count(_AUDIT) == 1
    for _ in range(3):
        await _pass(rec)

    rows = [p for a, p in audit.rows if a == _AUDIT]
    assert len(rows) == 1
    assert rows[0]["failed_reads"] == _N
    assert rows[0]["unsaved_close_ids"] == ["new-close"]
    assert "database is locked" in rows[0]["last_error"]
    assert rows[0]["note"]
    logs = rec_log.of("reconciler.liq_ids_unreadable")
    assert [lvl for lvl, _ in logs] == ["error"]
    assert logs[0][1]["failed_reads"] == _N
    assert len(rec_log.of("reconciler.liq_ids_load_err")) == _N + 3


@pytest.mark.asyncio
async def test_the_audit_repeats_on_a_new_et_day(db, et_now):
    """review 9 H2(c) — the marker is per ET day: the first failed read of the next ET day audits again, once."""
    _repo, st = await _store(db, ["old-1"], read_fails=None)
    audit = _AuditRec()
    rec = _rec(_Broker(), TradesRepo(db), st, audit)
    for _ in range(_N):
        await _pass(rec)
    assert audit.actions().count(_AUDIT) == 1

    et_now(_REAL_DT(2026, 9, 18, 16, 0, tzinfo=UTC))
    await _pass(rec)
    await _pass(rec)

    rows = [p for a, p in audit.rows if a == _AUDIT]
    assert [r["failed_reads"] for r in rows] == [_N, _N + 1]


@pytest.mark.asyncio
async def test_the_audit_day_is_the_new_york_day(db, et_now):
    """review 9 H2(c) — 22:30 ET and 01:00 ET the next day share a UTC date but are two ET days: two audits."""
    _repo, st = await _store(db, ["old-1"], read_fails=None)
    audit = _AuditRec()
    rec = _rec(_Broker(), TradesRepo(db), st, audit)
    et_now(_REAL_DT(2026, 9, 18, 2, 30, tzinfo=UTC))   # 2026-09-17 22:30 ET
    for _ in range(_N):
        await _pass(rec)
    et_now(_REAL_DT(2026, 9, 18, 5, 0, tzinfo=UTC))    # 2026-09-18 01:00 ET
    await _pass(rec)

    assert audit.actions().count(_AUDIT) == 2


@pytest.mark.asyncio
async def test_fewer_failed_reads_than_the_threshold_are_not_audited(db, et_now):
    """review 9 H2(c) control — reads that recover before the threshold leave no audit."""
    _repo, st = await _store(db, ["old-1"], read_fails=_N - 1)
    audit = _AuditRec()
    rec = _rec(_Broker(), TradesRepo(db), st, audit)
    for _ in range(_N + 2):
        await _pass(rec)

    assert rec._liq_ids_loaded is True
    assert st.gets == _N
    assert _AUDIT not in audit.actions()


def test_liq_ids_unreadable_is_a_warning_not_critical():
    """review 9 H2(c) — bookkeeping degradation: a health warning, never a red badge (in any mode)."""
    from app.api.health import (
        _classify_audit_action,
        is_critical_audit_action,
        is_critical_in_context,
    )

    assert _classify_audit_action(_AUDIT) == "warning"
    assert is_critical_audit_action(_AUDIT) is False
    assert is_critical_in_context(_AUDIT, mode="LIVE", in_rth=True) is False


# ───────────── (c) stop() makes a last save ─────────────


@pytest.mark.asyncio
async def test_stop_saves_ids_no_pass_could_save(db):
    """review 9 H2(c) — the passes could not read the list; stop() can, and appends this process's close, so the next process knows it (pre-fix: lost with the broker client, then a phantom row)."""
    trades = TradesRepo(db)
    repo, st = await _store(db, ["old-1"], read_fails=None)
    rec = _rec(_Broker(liquidation_ids=("new-close",)), trades, st)
    await _pass(rec)
    await _pass(rec)
    assert await repo.get(KEY) == ["old-1"]

    st.read_fails = 0
    await _stop(rec)

    assert await repo.get(KEY) == ["old-1", "new-close"]
    # A second stop() (lifespan shutdown after a soft_restart stopped it)
    # finds nothing unsaved: no read, no write.
    gets, sets = st.gets, st.sets
    await _stop(rec)
    assert (st.gets, st.sets) == (gets, sets)
    t = datetime.now(UTC) - timedelta(hours=2)
    b3 = _Broker(orders=[_order("new-close", side="SELL", price=101.0,
                                filled_at=t)], liquidation_ids=())
    audit3 = _AuditRec()
    out3 = await _pass(_rec(b3, trades, repo, audit3))
    assert out3["inserted"] == 0
    assert "RECONCILED_EXTERNAL_FILL" not in audit3.actions()


@pytest.mark.asyncio
async def test_stop_of_a_running_reconciler_flushes_after_its_loop_ends(db):
    """review 9 H2(c) — the soft_restart / shutdown path: start(), a pass whose read fails, then stop() ends the loop and saves the id."""
    repo, st = await _store(db, ["old-1"], read_fails=None)
    rec = Reconciler(alpaca=_Broker(liquidation_ids=("new-close",)),
                     trades=TradesRepo(db), audit_logger=_AuditRec(),
                     engine_state_repo=st, interval_seconds=3600)
    await rec.start()
    try:
        async def _first_read():
            while st.gets < 1:
                await asyncio.sleep(0.01)
        await asyncio.wait_for(_first_read(), timeout=30)
    finally:
        st.read_fails = 0
        await _stop(rec)

    assert rec._task is None
    assert await repo.get(KEY) == ["old-1", "new-close"]


@pytest.mark.asyncio
async def test_stop_never_writes_over_an_unreadable_list(db, rec_log):
    """review 9 H2(c) — the read still fails at stop(): nothing is written, the unsaved ids are logged at error level, and stop() returns normally."""
    repo, st = await _store(db, ["old-1"], read_fails=None)
    rec = _rec(_Broker(liquidation_ids=("new-close",)), TradesRepo(db), st)
    await _pass(rec)
    gets = st.gets

    await _stop(rec)

    assert st.gets == gets + 1
    assert st.sets == 0
    assert await repo.get(KEY) == ["old-1"]
    logs = rec_log.of("reconciler.liq_ids_unsaved_at_stop")
    assert [lvl for lvl, _ in logs] == ["error"]
    assert logs[0][1]["ids"] == ["new-close"]


@pytest.mark.asyncio
async def test_stop_survives_a_failed_last_write(db, rec_log):
    """review 9 H2(c) — the read at stop() works but the write fails: stop() still returns, the list is unchanged and the ids are logged."""
    repo, st = await _store(db, ["old-1"], write_fails=None)
    rec = _rec(_Broker(liquidation_ids=("new-close",)), TradesRepo(db), st)
    await _pass(rec)
    sets = st.sets

    await _stop(rec)

    assert st.sets == sets + 1
    assert await repo.get(KEY) == ["old-1"]
    logs = rec_log.of("reconciler.liq_ids_unsaved_at_stop")
    assert [lvl for lvl, _ in logs] == ["error"]
    assert logs[0][1]["ids"] == ["new-close"]


@pytest.mark.asyncio
async def test_stop_appends_to_the_current_saved_list_not_a_stale_copy(db):
    """review 9 H2(c) — the last pass's write failed and another writer saved since (the rebuilt reconciler after a soft_restart); stop() re-reads and appends."""
    repo, st = await _store(db, ["old-1"], write_fails=None)
    rec = _rec(_Broker(liquidation_ids=("new-close",)), TradesRepo(db), st)
    await _pass(rec)                          # read ok, write fails
    await repo.set(KEY, ["old-1", "other-new"])
    st.write_fails = 0

    await _stop(rec)

    assert await repo.get(KEY) == ["old-1", "other-new", "new-close"]


@pytest.mark.asyncio
async def test_stop_adds_only_ids_the_saved_list_lacks(db):
    """review 9 H2(c) — another writer already saved the id: stop() writes nothing and never duplicates it."""
    repo, st = await _store(db, ["old-1"], write_fails=None)
    rec = _rec(_Broker(liquidation_ids=("new-close",)), TradesRepo(db), st)
    await _pass(rec)
    await repo.set(KEY, ["old-1", "new-close"])
    st.write_fails = 0
    sets = st.sets

    await _stop(rec)

    assert st.sets == sets
    assert await repo.get(KEY) == ["old-1", "new-close"]


@pytest.mark.asyncio
async def test_stop_with_nothing_unsaved_does_no_io(db):
    """review 9 H2(c) control — every id already saved: stop() reads and writes nothing."""
    repo, st = await _store(db, ["old-1"])
    rec = _rec(_Broker(liquidation_ids=("c-1",)), TradesRepo(db), st)
    await _pass(rec)
    gets, sets = st.gets, st.sets

    await _stop(rec)

    assert (st.gets, st.sets) == (gets, sets)
    assert await repo.get(KEY) == ["old-1", "c-1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("hang", ["get", "set"])
async def test_stop_flush_is_bounded(hang):
    """review 9 H2(c) — a hung read or write cannot hold stop(): the flush gives up after FINAL_FLUSH_TIMEOUT_S and stop() returns normally."""

    class _Hang:
        def __init__(self):
            self.sets = 0

        async def get(self, key):
            if hang == "get":
                await asyncio.Event().wait()
            return ["old-1"]

        async def set(self, key, value):
            self.sets += 1
            await asyncio.Event().wait()

    store = _Hang()
    rec = Reconciler(alpaca=_Broker(liquidation_ids=("x",)), trades=None,
                     audit_logger=_AuditRec(), engine_state_repo=store)
    rec.FINAL_FLUSH_TIMEOUT_S = 0.05

    await asyncio.wait_for(rec.stop(), timeout=5.0)

    assert store.sets == (1 if hang == "set" else 0)
