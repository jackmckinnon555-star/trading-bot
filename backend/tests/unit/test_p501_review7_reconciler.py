"""P.101 review 7 — reconciler regressions pinned.

C3 — Direction 3 vs a SHORT row's own buy-to-cover. The review 6 #12 fix
counted this install's own working close as a sale, but the "sold after
entry" scan skipped every order whose side was not a sell. A CLOSED short row
whose buy-to-cover was still queued at the broker was re-opened under it (pnl
wiped), and the next close() sent a second cover. The fix scans the row's
closing side too: a SELL row (or a row whose side cannot be read) counts sells
AND buys; a BUY row still counts sells only.
"""
from __future__ import annotations

import contextlib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from app.db.repos.slippage_repo import SlippageRepo
from app.db.repos.trades_repo import TradesRepo
from app.modules.executor.paper import PaperExecutor
from app.modules.executor.reconciler import Reconciler
from app.modules.risk.sizing import OrderPlan

from tests.unit.test_p501_review6_reconciler import (
    _AuditRec,
    _Broker,
    _order,
    _SubmitAlpaca,
    _written_before_the_pass,
)

_ENTRY_AT = datetime.now(UTC) - timedelta(days=1)


def _plan(side):
    long_ = side == "BUY"
    return OrderPlan(
        symbol="AAPL", side=side, qty=10, entry_price=100.0,
        stop_price=98.0 if long_ else 102.0,
        target_price=104.0 if long_ else 96.0,
        stop_limit_price=97.9 if long_ else 102.1,
        max_hold_seconds=3600, price_tier="MID", atr_stop_mult=1.5,
        atr_target_mult=3.0, hold_mult=1.0, binding_cap="risk",
    )


async def _closed_row(db, *, side, entry_time=_ENTRY_AT):
    """A row close() wrote CLOSED at a quote mark while its close was queued
    at the broker (the after-hours close probe)."""
    trades = TradesRepo(db)
    ex = PaperExecutor(
        alpaca=_SubmitAlpaca("ord-aapl"), trades=trades,
        slippage=SlippageRepo(db), mode="PAPER",
    )
    res = await ex.submit(_plan(side), signal_score=0.7, signal_tags=["t"])
    assert res is not None
    await trades.update_fields(
        res.trade_id, alpaca_order_id="ord-aapl", sm_state="CLOSED",
        status="CLOSED", reason="HUMAN_SELL", pnl=5.0, exit_price=99.5,
        exit_time=datetime.now(UTC).replace(tzinfo=None),
        entry_time=entry_time.replace(tzinfo=None),
    )
    # Review 8 — clock-robust: the P.102 same-pass guard must not decide.
    await _written_before_the_pass(db, res.trade_id)
    assert (await trades.get(res.trade_id)).side == side
    return trades, res.trade_id


def _broker(side, *extra, liquidation_ids=("close-q",)):
    """The row's own entry order (filled at _ENTRY_AT) plus `extra` orders;
    the broker still holds the full position in the row's direction."""
    return _Broker(
        orders=[_order("ord-aapl", side=side, filled_at=_ENTRY_AT), *extra],
        positions=[
            SimpleNamespace(symbol="AAPL", qty=10 if side == "BUY" else -10)
        ],
        liquidation_ids=liquidation_ids,
    )


def _cover(status="accepted", *, oid="close-q", filled=False):
    """A buy-to-cover 6h after entry: working (no fill) or filled @ 99."""
    if filled:
        return _order(oid, side="BUY", status="filled", price=99.0,
                      filled_at=_ENTRY_AT + timedelta(hours=6))
    return _order(oid, side="BUY", status=status, price=None, filled_at=None,
                  submitted_at=_ENTRY_AT + timedelta(hours=6))


async def _ingested_by_an_earlier_pass(db, trades, *fills):
    """Review 8 — clock-robust foreign fills: an earlier pass (no position,
    so Direction 3 does nothing) books each fill as its RECONCILED row, then
    the row is backdated. Left for the pass under test, Direction 1 inserted
    it DURING that pass with a whole-second CURRENT_TIMESTAMP updated_at; when
    the pass straddled a second boundary the P.102 guard skipped the position
    and decided the test instead of the rule."""
    out = await Reconciler(alpaca=_Broker(orders=list(fills)), trades=trades,
                           audit_logger=_AuditRec()).run_once()
    assert out["inserted"] == len(fills)
    assert out["readopted"] == 0
    for f in fills:
        row = await trades.get_by_alpaca_order_id(f.id)
        assert row is not None
        assert row.status == "RECONCILED"
        await _written_before_the_pass(db, row.id)


async def _assert_still_closed(trades, tid, audit=None):
    row = await trades.get(tid)
    assert row.status == "CLOSED"
    assert row.reason == "HUMAN_SELL"
    assert row.pnl == pytest.approx(5.0)
    assert "orphan_readopted" not in list(row.signal_tags or [])
    if audit is not None:
        assert "RECONCILED_ORPHAN_READOPTED" not in audit.actions()


# ───────────── C3 — the short row's own working cover is a sale ─────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status",
    ["accepted", "new", "pending_new", "held", "partially_filled", "ACCEPTED"],
)
async def test_short_own_working_cover_blocks_readopt(db, status):
    """review 7 C3 — a CLOSED short's own buy-to-cover still working at the
    broker blocks the re-adopt (pre-fix: readopted=1, row OPEN, pnl None)."""
    trades, tid = await _closed_row(db, side="SELL")
    audit = _AuditRec()

    out = await Reconciler(
        alpaca=_broker("SELL", _cover(status)), trades=trades,
        audit_logger=audit,
    ).run_once()

    assert out["readopted"] == 0
    await _assert_still_closed(trades, tid, audit)


@pytest.mark.asyncio
async def test_short_repeated_passes_never_readopt_under_queued_cover(db):
    """review 7 C3 — the queued cover stays working across passes; no pass
    re-opens the short row."""
    trades, tid = await _closed_row(db, side="SELL")
    rec = Reconciler(alpaca=_broker("SELL", _cover()), trades=trades,
                     audit_logger=_AuditRec())

    for _ in range(3):
        assert (await rec.run_once())["readopted"] == 0
    await _assert_still_closed(trades, tid)


@pytest.mark.asyncio
async def test_short_entry_saved_after_fill_still_blocked(db):
    """review 7 C3 — the executor stamps entry_time just after an instant
    fill, so the short's own entry SELL is not 'after entry': only the cover
    can block (pre-fix: readopted=1)."""
    trades, tid = await _closed_row(
        db, side="SELL", entry_time=_ENTRY_AT + timedelta(seconds=2)
    )

    out = await Reconciler(
        alpaca=_broker("SELL", _cover()), trades=trades,
        audit_logger=_AuditRec(),
    ).run_once()

    assert out["readopted"] == 0
    await _assert_still_closed(trades, tid)


@pytest.mark.asyncio
async def test_short_filled_cover_after_entry_blocks_readopt(db):
    """review 7 C3 — a filled buy after a short's entry is the analogue of a
    long's later sell: the live short may be another install's re-entry, so
    hands off (pre-fix: readopted=1)."""
    trades, tid = await _closed_row(db, side="SELL")
    cover = _cover(oid="foreign-cover", filled=True)
    await _ingested_by_an_earlier_pass(db, trades, cover)

    out = await Reconciler(
        alpaca=_broker("SELL", cover, liquidation_ids=()),
        trades=trades, audit_logger=_AuditRec(),
    ).run_once()

    assert out["readopted"] == 0
    await _assert_still_closed(trades, tid)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status", ["canceled", "cancelled", "expired", "rejected", "CANCELED"]
)
async def test_short_own_cover_ended_without_fill_still_readopts(db, status):
    """review 7 C3 control — a cover that ended with no fill bought nothing:
    the P.89 phantom-close re-adopt still fires for shorts."""
    trades, tid = await _closed_row(db, side="SELL")
    audit = _AuditRec()

    out = await Reconciler(
        alpaca=_broker("SELL", _cover(status)), trades=trades,
        audit_logger=audit,
    ).run_once()

    assert out["readopted"] == 1
    row = await trades.get(tid)
    assert row.status == "OPEN"
    assert row.pnl is None
    assert "RECONCILED_ORPHAN_READOPTED" in audit.actions()


@pytest.mark.asyncio
async def test_short_foreign_working_cover_does_not_block_readopt(db):
    """review 7 C3 scope — only THIS install's recorded cover counts while
    working; an unprovable working buy does not hide a naked short orphan."""
    trades, tid = await _closed_row(db, side="SELL")

    out = await Reconciler(
        alpaca=_broker("SELL", _cover(oid="someone-else")), trades=trades,
        audit_logger=_AuditRec(),
    ).run_once()

    assert out["readopted"] == 1
    assert (await trades.get(tid)).status == "OPEN"


@pytest.mark.asyncio
async def test_short_later_sell_still_blocks_readopt(db):
    """review 7 C3 no-loosening (review 8 strengthened) — a foreign filled sell after a short row's entry still blocks the re-adopt (a closing-side-only scan for shorts would re-open it)."""
    # The row's own entry SELL fills AT entry_time, so it is not "after
    # entry"; only the foreign sell 2h later can block. (The pre-review-8
    # version made the own entry look later by moving entry_time back, which
    # pinned an accident instead of the rule.)
    trades, tid = await _closed_row(db, side="SELL")
    later_sell = _order("foreign-sell", side="SELL", status="filled",
                        price=101.0, filled_at=_ENTRY_AT + timedelta(hours=2))
    await _ingested_by_an_earlier_pass(db, trades, later_sell)

    out = await Reconciler(
        alpaca=_broker("SELL", later_sell, liquidation_ids=()), trades=trades,
        audit_logger=_AuditRec(),
    ).run_once()

    assert out["readopted"] == 0
    await _assert_still_closed(trades, tid)


@pytest.mark.asyncio
async def test_short_entry_sell_alone_does_not_block_readopt(db):
    """review 7 C3 control (review 8) — with no later order, the short's own entry SELL (filled at entry) is not a sale after entry: the orphan is re-adopted."""
    trades, tid = await _closed_row(db, side="SELL")

    out = await Reconciler(
        alpaca=_broker("SELL", liquidation_ids=()), trades=trades,
        audit_logger=_AuditRec(),
    ).run_once()

    assert out["readopted"] == 1
    assert (await trades.get(tid)).status == "OPEN"


@pytest.mark.asyncio
async def test_long_row_does_not_count_buys(db):
    """review 7 C3 scope — a long row's scan is unchanged: a later filled buy
    is not a sale of it, so a phantom-closed long is still re-adopted."""
    trades, tid = await _closed_row(db, side="BUY")
    later_buy = _order("foreign-buy", side="BUY", status="filled", price=101.0,
                       filled_at=_ENTRY_AT + timedelta(hours=2))
    await _ingested_by_an_earlier_pass(db, trades, later_buy)

    out = await Reconciler(
        alpaca=_broker("BUY", later_buy, liquidation_ids=()), trades=trades,
        audit_logger=_AuditRec(),
    ).run_once()

    assert out["readopted"] == 1
    assert (await trades.get(tid)).status == "OPEN"


@pytest.mark.asyncio
async def test_long_row_own_working_buy_does_not_block(db):
    """review 7 C3 scope — for a long row even this install's own working BUY
    in the liquidation ids is not a sale (buys are scanned for non-BUY rows
    only)."""
    trades, tid = await _closed_row(db, side="BUY")

    out = await Reconciler(
        alpaca=_broker("BUY", _cover()), trades=trades,
        audit_logger=_AuditRec(),
    ).run_once()

    assert out["readopted"] == 1
    assert (await trades.get(tid)).status == "OPEN"


class _SideBlurredTrades(TradesRepo):
    """list_recent returns the rows with an unreadable side (None)."""

    async def list_recent(self, *, limit: int = 50):
        rows = await super().list_recent(limit=limit)
        for r in rows:
            r.side = None
        return rows


@pytest.mark.asyncio
async def test_unreadable_row_side_scans_both_sides(db):
    """review 7 C3 fail-safe — a row whose side cannot be read is not assumed
    long: its own working buy still blocks the re-adopt."""
    _trades, tid = await _closed_row(db, side="SELL")
    trades = _SideBlurredTrades(db)

    out = await Reconciler(
        alpaca=_broker("SELL", _cover()), trades=trades,
        audit_logger=_AuditRec(),
    ).run_once()

    assert out["readopted"] == 0
    await _assert_still_closed(TradesRepo(db), tid)


@pytest.mark.asyncio
async def test_unreadable_row_side_with_a_long_position_still_scans_buys(db):
    """review 7 C3 fail-safe (review 8) — the scan sides come from the ROW side, not the position sign: side None, +10 held, own working BUY blocks."""
    _trades, tid = await _closed_row(db, side="BUY")
    trades = _SideBlurredTrades(db)
    b = _broker("BUY", _cover())
    assert [float(p.qty) for p in b.positions] == [10.0]

    out = await Reconciler(alpaca=b, trades=trades,
                           audit_logger=_AuditRec()).run_once()

    assert out["readopted"] == 0
    await _assert_still_closed(TradesRepo(db), tid)


# ───────────── C3 end to end — no second cover after the pass ─────────────


class _CoverBroker(_Broker):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.close_calls: list = []

    async def close_position(self, symbol, qty=None):
        self.close_calls.append((symbol, qty))
        return SimpleNamespace(id="close-2", filled_avg_price=None,
                               status="accepted", symbol=symbol, qty=qty)

    async def cancel_order(self, order_id):
        return None


@pytest.mark.asyncio
async def test_no_second_cover_after_reconcile_pass(db):
    """review 7 C3 end to end — after the pass the short row is still CLOSED,
    so a later close() of it sends nothing (pre-fix: the row came back OPEN
    and close() sent one more 10-share cover on top of the queued one)."""
    trades, tid = await _closed_row(db, side="SELL")
    b = _broker("SELL", _cover())
    await Reconciler(alpaca=b, trades=trades, audit_logger=_AuditRec()).run_once()

    cb = _CoverBroker(orders=b.orders, positions=b.positions,
                      liquidation_ids=("close-q",))
    ex = PaperExecutor(alpaca=cb, trades=trades, slippage=SlippageRepo(db),
                       mode="PAPER")
    # Only the broker calls matter here, not how close() reports the refusal.
    with contextlib.suppress(Exception):
        await ex.close(tid, reason="MAX_HOLD")

    assert cb.close_calls == []
    await _assert_still_closed(trades, tid)
