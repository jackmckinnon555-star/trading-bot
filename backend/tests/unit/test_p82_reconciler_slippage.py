"""P.82 — realized-slippage observation on reconciler entry-fill recovery.

On the shared paper account the trade-updates stream delivers nothing, so
the reconciler's REST fill sync is the only place the bot can observe its
own realized entry slippage (intended price at submit vs the broker's
actual fill). slippage_log had been EMPTY since the stream died — leaving
the CostModel uncalibratable against reality. These tests pin:

  * a recovered entry fill inserts ONE slippage row (signal=intended,
    fill=broker, signed adverse-positive bps, broker fill timestamp),
  * the sign convention on both sides (BUY pays up = positive;
    SELL fills low = positive),
  * no repo wired / unusable intended price / a raising repo never
    breaks the tick or the entry recovery itself.
"""
from __future__ import annotations

from datetime import UTC

import pytest

from app.db.repos.slippage_repo import SlippageRepo
from app.modules.executor.reconciler import Reconciler

from tests.unit.test_p80_fill_sync import (
    _FILLED_AT,
    _Alpaca,
    _AuditRecorder,
    _open_pending_trade,
    _parent,
)


@pytest.mark.asyncio
async def test_recovered_entry_fill_records_slippage_row(db):
    """Intended 333.23, broker fill 333.91 (BUY) → one row at +20.4 bps
    stamped with the broker fill time (naive UTC)."""
    trades, tid = await _open_pending_trade(db)
    slippage = SlippageRepo(db)
    alpaca = _Alpaca(orders=[_parent("ord-123", price=333.91)])

    out = await Reconciler(
        alpaca=alpaca,
        trades=trades,
        audit_logger=_AuditRecorder(),
        slippage_repo=slippage,
    ).run_once()

    assert out["entry_fills"] == 1
    rows = await slippage.recent_for_symbol("AAPL")
    assert len(rows) == 1
    row = rows[0]
    assert row.signal_price == pytest.approx(333.23)
    assert row.fill_price == pytest.approx(333.91)
    expected_bps = (333.91 - 333.23) / 333.23 * 10_000.0
    assert row.slippage_bps == pytest.approx(expected_bps, abs=0.01)
    assert row.trade_id == tid
    assert row.ts == _FILLED_AT.astimezone(UTC).replace(tzinfo=None)


@pytest.mark.asyncio
async def test_sell_side_sign_is_adverse_positive(db):
    """A SELL filling BELOW the intended price received less — positive
    (adverse) slippage under the sign convention."""
    trades, tid = await _open_pending_trade(
        db, order_id="ord-s", symbol="MSFT", side="SELL"
    )
    slippage = SlippageRepo(db)
    # Intended entry (from _plan) is 333.23; fill 0.5 lower.
    alpaca = _Alpaca(
        orders=[_parent("ord-s", symbol="MSFT", side="SELL", price=332.73)]
    )

    await Reconciler(
        alpaca=alpaca, trades=trades, slippage_repo=slippage
    ).run_once()

    rows = await slippage.recent_for_symbol("MSFT")
    assert len(rows) == 1
    assert rows[0].slippage_bps > 0


@pytest.mark.asyncio
async def test_no_repo_wired_recovery_still_works(db):
    """slippage_repo=None (the pre-P.82 construction) — entry recovery is
    unchanged and nothing raises."""
    trades, tid = await _open_pending_trade(db)
    alpaca = _Alpaca(orders=[_parent("ord-123", price=333.91)])

    out = await Reconciler(alpaca=alpaca, trades=trades).run_once()

    assert out["entry_fills"] == 1
    t = await trades.get(tid)
    assert t.entry_price == pytest.approx(333.91)


@pytest.mark.asyncio
async def test_unusable_intended_price_records_nothing(db):
    """A zero intended price is a data bug upstream, not a 100% slippage
    event — no row is written, but the entry still recovers."""
    trades, tid = await _open_pending_trade(db)
    # Simulate a row whose intended entry price was never persisted.
    await trades.update_fields(tid, entry_price=0.0)
    slippage = SlippageRepo(db)
    alpaca = _Alpaca(orders=[_parent("ord-123", price=333.91)])

    out = await Reconciler(
        alpaca=alpaca, trades=trades, slippage_repo=slippage
    ).run_once()

    assert out["entry_fills"] == 1
    assert await slippage.recent_for_symbol("AAPL") == []


@pytest.mark.asyncio
async def test_raising_repo_never_breaks_the_tick(db):
    """A broken slippage insert must not break fill recovery (best-effort
    posture, mirrors the audit emission)."""

    class _Boom:
        async def insert(self, **kw):
            raise RuntimeError("db locked")

    trades, tid = await _open_pending_trade(db)
    alpaca = _Alpaca(orders=[_parent("ord-123", price=333.91)])

    out = await Reconciler(
        alpaca=alpaca, trades=trades, slippage_repo=_Boom()
    ).run_once()

    assert out["entry_fills"] == 1
    t = await trades.get(tid)
    assert t.entry_price == pytest.approx(333.91)
