"""P.101 review 8 — the reconciler's saved liquidation ids after a failed read.

G3 — `_liq_ids_loaded` was set BEFORE the engine_state read of
'reconciler_liquidation_order_ids'. One failed read (a locked database at
boot) was never retried, so for the life of the process:
  * Direction 3 re-opened a CLOSED row under its own queued close known only
    from the saved ids (the review 6 #12 hole came back);
  * Direction 1 booked this install's own pre-restart close fills as
    RECONCILED "external" rows with a "not this bot's decision" audit;
  * the first close the process sent wrote ONLY its own ids over the saved
    list, erasing the history for every later process (phantom rows after
    the next restart, and paper._own_close_ids lost them too).
The fix marks the ids loaded only after a successful read (retried on each
pass), saves nothing while they are unread, and while unread treats a
working closing-side order as possibly ours (Direction 3) and defers the
external RECONCILED ingest (Direction 1). With no engine_state repo nothing
is ever "unread" and review 6 behaviour is unchanged.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from app.db.repos.engine_state_repo import EngineStateRepo
from app.db.repos.trades_repo import TradesRepo
from app.modules.executor.reconciler import Reconciler

from tests.unit.test_p501_review6_reconciler import (
    _ENTRY_AT,
    _AuditRec,
    _Broker,
    _closed_row_with_queued_close,
    _d3_broker,
    _order,
    _working_close,
)

KEY = "reconciler_liquidation_order_ids"


class _FlakyState:
    """The real repo; get(KEY) raises `fails` times (None = forever), then
    reads normally. Counts reads and writes of KEY."""

    def __init__(self, repo, fails=1):
        self.repo = repo
        self.fails = fails
        self.gets = 0
        self.sets = 0

    async def get(self, key):
        if key == KEY:
            self.gets += 1
            if self.fails is None or self.fails > 0:
                if self.fails is not None:
                    self.fails -= 1
                raise RuntimeError("database is locked")
        return await self.repo.get(key)

    async def set(self, key, value):
        if key == KEY:
            self.sets += 1
        await self.repo.set(key, value)


async def _state(db, ids, *, fails=1):
    repo = EngineStateRepo(db)
    if ids is not None:
        await repo.set(KEY, list(ids))
    return repo, _FlakyState(repo, fails)


def _rec(broker, trades, st, audit=None):
    return Reconciler(alpaca=broker, trades=trades,
                      audit_logger=audit or _AuditRec(), engine_state_repo=st)


# ───────────── the saved list: retried, never overwritten ─────────────


@pytest.mark.asyncio
async def test_a_failed_read_is_retried_and_the_saved_history_is_kept(db):
    """review 8 G3 — a failed read is retried next pass and a later close is appended to the saved list (pre-fix: 1 read, store == ['new-close'])."""
    repo, st = await _state(db, ["close-q", "old-1", "old-2"])
    broker = _Broker(liquidation_ids=())
    rec = _rec(broker, TradesRepo(db), st)

    await rec.run_once()                 # read fails
    assert rec._liq_ids_loaded is False
    await rec.run_once()                 # retried, succeeds
    assert rec._liq_ids_loaded is True
    broker.liquidation_order_ids = {"new-close"}
    await rec.run_once()

    assert st.gets == 2
    assert await repo.get(KEY) == ["close-q", "old-1", "old-2", "new-close"]


@pytest.mark.asyncio
async def test_a_close_sent_during_the_failed_pass_is_saved_after_the_retry(db):
    """review 8 G3 — the failing pass writes nothing; the first readable pass appends this process's close to the saved list (pre-fix: ['new-close'])."""
    repo, st = await _state(db, ["old-1", "old-2"])
    rec = _rec(_Broker(liquidation_ids=("new-close",)), TradesRepo(db), st)

    await rec.run_once()
    assert st.sets == 0
    assert await repo.get(KEY) == ["old-1", "old-2"]

    await rec.run_once()
    assert st.sets == 1
    assert await repo.get(KEY) == ["old-1", "old-2", "new-close"]


@pytest.mark.asyncio
async def test_nothing_is_written_while_the_read_keeps_failing(db):
    """review 8 G3 — every pass retries the read and none writes over the unread saved list."""
    repo, st = await _state(db, ["old-1"], fails=None)
    rec = _rec(_Broker(liquidation_ids=("new-close",)), TradesRepo(db), st)

    for _ in range(3):
        await rec.run_once()

    assert st.gets == 3
    assert st.sets == 0
    assert rec._liq_ids_loaded is False
    assert await repo.get(KEY) == ["old-1"]


@pytest.mark.asyncio
async def test_a_healthy_read_is_done_once(db):
    """review 8 G3 control — a successful read (even of a missing key) counts as loaded: one read per process, new ids saved at once."""
    repo, st = await _state(db, None, fails=0)
    rec = _rec(_Broker(liquidation_ids=("c-1",)), TradesRepo(db), st)

    for _ in range(3):
        await rec.run_once()

    assert st.gets == 1
    assert st.sets == 1
    assert await repo.get(KEY) == ["c-1"]


@pytest.mark.asyncio
async def test_a_restart_after_a_failed_read_does_not_ingest_own_closes(db):
    """review 8 G3 end to end — after process 2's failed read and a new close, process 3 still knows 'close-q' (pre-fix: a phantom RECONCILED SELL)."""
    trades = TradesRepo(db)
    _repo, st = await _state(db, ["close-q", "old-1", "old-2"])
    b2 = _Broker(liquidation_ids=())
    rec2 = _rec(b2, trades, st)
    await rec2.run_once()
    await rec2.run_once()
    b2.liquidation_order_ids = {"new-close"}
    await rec2.run_once()

    t = datetime.now(UTC) - timedelta(hours=2)
    b3 = _Broker(orders=[_order("close-q", side="SELL", price=101.0,
                                filled_at=t)], liquidation_ids=())
    audit3 = _AuditRec()
    out3 = await _rec(b3, trades, EngineStateRepo(db), audit3).run_once()

    assert out3["inserted"] == 0
    assert await trades.get_by_alpaca_order_id("close-q") is None
    assert "RECONCILED_EXTERNAL_FILL" not in audit3.actions()


# ───────────── Direction 1 while the saved ids are unread ─────────────


@pytest.mark.asyncio
async def test_own_close_fill_is_not_booked_external_while_ids_unread(db):
    """review 8 G3 Direction 1 — an own pre-restart close fill is not booked RECONCILED on the failing pass (pre-fix: phantom row + audit)."""
    trades = TradesRepo(db)
    _repo, st = await _state(db, ["close-q"])
    t = datetime.now(UTC) - timedelta(hours=20)
    broker = _Broker(orders=[_order("close-q", side="SELL", price=101.0,
                                    filled_at=t)], liquidation_ids=())
    audit = _AuditRec()
    rec = _rec(broker, trades, st, audit)

    out1 = await rec.run_once()
    out2 = await rec.run_once()

    assert (out1["inserted"], out2["inserted"]) == (0, 0)
    assert await trades.get_by_alpaca_order_id("close-q") is None
    assert "RECONCILED_EXTERNAL_FILL" not in audit.actions()


@pytest.mark.asyncio
async def test_external_fill_is_deferred_not_dropped(db):
    """review 8 G3 Direction 1 control — a genuinely external fill waits for the readable pass, then is ingested as before."""
    trades = TradesRepo(db)
    _repo, st = await _state(db, ["close-q"])
    t = datetime.now(UTC) - timedelta(hours=20)
    broker = _Broker(orders=[_order("ext-1", side="BUY", price=50.0,
                                    filled_at=t)], liquidation_ids=())
    audit = _AuditRec()
    rec = _rec(broker, trades, st, audit)

    assert (await rec.run_once())["inserted"] == 0
    assert await trades.get_by_alpaca_order_id("ext-1") is None
    assert (await rec.run_once())["inserted"] == 1
    row = await trades.get_by_alpaca_order_id("ext-1")
    assert row is not None
    assert row.status == "RECONCILED"
    assert "RECONCILED_EXTERNAL_FILL" in audit.actions()


@pytest.mark.asyncio
async def test_no_engine_state_repo_ingests_an_external_fill_at_once(db):
    """review 8 G3 no-repo control — with no engine_state repo nothing is unread: the external fill is ingested on the first pass."""
    trades = TradesRepo(db)
    t = datetime.now(UTC) - timedelta(hours=20)
    broker = _Broker(orders=[_order("ext-1", side="BUY", price=50.0,
                                    filled_at=t)], liquidation_ids=())

    out = await Reconciler(alpaca=broker, trades=trades,
                           audit_logger=_AuditRec()).run_once()

    assert out["inserted"] == 1
    row = await trades.get_by_alpaca_order_id("ext-1")
    assert row is not None
    assert row.status == "RECONCILED"


@pytest.mark.asyncio
async def test_own_stamped_entry_is_still_adopted_while_ids_unread(db):
    """review 8 G3 Direction 1 control — the P.90 B5 own-entry adoption (an OPEN row the caps count) is not deferred while the ids are unread."""
    from app.modules.market_data.alpaca_client import _instance_tag

    trades = TradesRepo(db)
    _repo, st = await _state(db, ["close-q"], fails=None)
    t = datetime.now(UTC) - timedelta(hours=3)
    entry = _order("ord-own", symbol="MSFT", qty=5, price=410.0, filled_at=t)
    entry.client_order_id = f"tra-{_instance_tag()}-abcdef123456"
    broker = _Broker(orders=[entry],
                     positions=[SimpleNamespace(symbol="MSFT", qty=5)])
    out = await _rec(broker, trades, st).run_once()

    assert out["inserted"] == 1
    row = await trades.get_by_alpaca_order_id("ord-own")
    assert row is not None
    assert row.status == "OPEN"


# ───────────── Direction 3 (review 6 #12) while the saved ids are unread ─────────────


@pytest.mark.asyncio
async def test_queued_own_close_known_only_from_saved_ids_blocks_readopt_after_a_failed_read(db):
    """review 8 G3 Direction 3 — a queued own close known only from the saved ids blocks the re-adopt on every pass (pre-fix: [1,0,0], row OPEN)."""
    trades, tid = await _closed_row_with_queued_close(db)
    _repo, st = await _state(db, ["close-q"])
    audit = _AuditRec()
    rec = _rec(_d3_broker(_working_close("accepted"), liquidation_ids=()),
               trades, st, audit)

    outs = [(await rec.run_once())["readopted"] for _ in range(3)]

    assert outs == [0, 0, 0]
    assert st.gets == 2
    row = await trades.get(tid)
    assert row.status == "CLOSED"
    assert row.reason == "HUMAN_SELL"
    assert row.pnl == pytest.approx(5.0)
    assert "RECONCILED_ORPHAN_READOPTED" not in audit.actions()


@pytest.mark.asyncio
async def test_foreign_working_sell_readopts_once_the_ids_are_read(db):
    """review 8 G3 Direction 3 control — an unprovable working sell holds the re-adopt only while unread; the next readable pass re-adopts."""
    trades, tid = await _closed_row_with_queued_close(db)
    _repo, st = await _state(db, ["close-q"])
    rec = _rec(
        _d3_broker(_working_close("accepted", oid="someone-else"),
                   liquidation_ids=()),
        trades, st,
    )

    assert (await rec.run_once())["readopted"] == 0
    assert (await trades.get(tid)).status == "CLOSED"
    assert (await rec.run_once())["readopted"] == 1
    assert (await trades.get(tid)).status == "OPEN"


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["canceled", "expired", "rejected"])
async def test_orphan_with_only_an_ended_close_readopts_while_ids_unread(db, status):
    """review 8 G3 Direction 3 control — only WORKING orders count while unread: a close that ended with no fill still lets the re-adopt fire."""
    trades, tid = await _closed_row_with_queued_close(db)
    _repo, st = await _state(db, ["close-q"], fails=None)
    out = await _rec(_d3_broker(_working_close(status), liquidation_ids=()),
                     trades, st).run_once()

    assert out["readopted"] == 1
    assert (await trades.get(tid)).status == "OPEN"


@pytest.mark.asyncio
async def test_working_sell_submitted_before_entry_does_not_block_while_ids_unread(db):
    """review 8 G3 Direction 3 control — while unread, a working sell submitted BEFORE the row's entry is still not a sale of it."""
    trades, tid = await _closed_row_with_queued_close(db)
    _repo, st = await _state(db, ["close-q"], fails=None)
    stale = _working_close("accepted", oid="someone-else",
                           submitted_at=_ENTRY_AT - timedelta(hours=2))

    out = await _rec(_d3_broker(stale, liquidation_ids=()), trades,
                     st).run_once()

    assert out["readopted"] == 1
    assert (await trades.get(tid)).status == "OPEN"


@pytest.mark.asyncio
async def test_working_buy_on_a_long_row_does_not_block_while_ids_unread(db):
    """review 8 G3 Direction 3 control — the unread guard counts closing-side orders only: a working BUY is no sale of a long row."""
    trades, tid = await _closed_row_with_queued_close(db)
    _repo, st = await _state(db, ["close-q"], fails=None)
    working_buy = _order("someone-else", side="BUY", status="accepted",
                         price=None, filled_at=None,
                         submitted_at=_ENTRY_AT + timedelta(hours=6))

    out = await _rec(_d3_broker(working_buy, liquidation_ids=()), trades,
                     st).run_once()

    assert out["readopted"] == 1
    assert (await trades.get(tid)).status == "OPEN"


@pytest.mark.asyncio
async def test_no_engine_state_repo_keeps_review6_behaviour(db):
    """review 8 G3 no-repo control — with no repo nothing is unread: a foreign working sell does not block the re-adopt (as in review 6)."""
    trades, tid = await _closed_row_with_queued_close(db)
    out = await Reconciler(
        alpaca=_d3_broker(_working_close("accepted", oid="someone-else"),
                          liquidation_ids=()),
        trades=trades, audit_logger=_AuditRec(),
    ).run_once()

    assert out["readopted"] == 1
    assert (await trades.get(tid)).status == "OPEN"
