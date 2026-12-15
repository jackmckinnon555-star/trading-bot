"""Full-app-audit fixes — PaperExecutor robustness.

1. A failed trade-load on an exit fill must NOT fall through to the entry
   path (which would overwrite entry_price and leave the row OPEN).
2. A 0-qty fill must never close a position.
3. A LIVE submit must be blocked when the persistent kill flag is active
   (defense-in-depth at the order choke point).
"""
from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.db.repos.slippage_repo import SlippageRepo
from app.db.repos.trades_repo import TradesRepo
from app.modules.executor.paper import PaperExecutor
from app.modules.market_data.models import Fill, OrderRef
from app.modules.risk.sizing import OrderPlan

PARENT = "p-1"


class _Alpaca:
    # P.91 Batch 3 — the executor asserts its broker's venue matches its
    # mode (LIVE needs a live-venue client; PAPER refuses one). The double
    # declares its venue per test: PAPER tests use the default, the two
    # LIVE tests pass venue="live".
    def __init__(self, venue: str = "paper"):
        self.submitted = 0
        self.venue = venue

    async def submit_bracket(self, req):
        self.submitted += 1
        return OrderRef(
            id=PARENT, client_order_id="c", symbol="AAPL", side="BUY", qty=10,
            status="new", submitted_at=datetime.now(UTC), legs=[],
        )

    async def close_position(self, symbol, qty=None):
        return None

    async def get_quote(self, symbol):
        # P.100 review C23 — a fresh quote at the plan entry (100.0): a LIVE
        # entry with no quote to bound its price is now refused.
        from tests.unit._live_executor_harness import fresh_quote

        return fresh_quote(symbol, 100.0)

    async def get_account(self):
        # P.60.F — the LIVE ceilings gate reads the account at submit.
        from types import SimpleNamespace

        return SimpleNamespace(equity=100_000.0)

    async def list_positions(self):
        return []


def _plan(side="BUY"):
    return OrderPlan(
        symbol="AAPL", side=side, qty=10, entry_price=100.0, stop_price=98.0,
        target_price=104.0, stop_limit_price=97.9, max_hold_seconds=3600,
        price_tier="MID", atr_stop_mult=1.5, atr_target_mult=3.0,
        hold_mult=1.0, binding_cap="risk",
    )


def _fill(price, *, side="SELL", qty=10):
    return Fill(order_id=PARENT, client_order_id="c", symbol="AAPL",
                side=side, qty=qty, price=price, ts=datetime.now(UTC), leg=None)


async def _open(db, mode="PAPER"):
    trades = TradesRepo(db)
    ex = PaperExecutor(alpaca=_Alpaca(), trades=trades,
                       slippage=SlippageRepo(db), mode=mode)
    res = await ex.submit(_plan(), signal_score=0.5, signal_tags=["t"])
    assert res is not None
    return ex, trades, res.trade_id


@pytest.mark.asyncio
async def test_failed_trade_load_does_not_corrupt_entry(db):
    ex, trades, tid = await _open(db)
    await ex.handle_fill(_fill(100.0, side="BUY"), signal_price=100.0)  # entry

    async def _boom(_):
        raise RuntimeError("db down")

    orig = ex.trades.get
    ex.trades.get = _boom  # type: ignore[assignment]
    # A flipped-side exit fill arrives while the load fails → must NOT
    # close, must NOT overwrite entry_price.
    await ex.handle_fill(_fill(104.0, side="SELL"), signal_price=None)
    ex.trades.get = orig  # type: ignore[assignment]

    t = await trades.get(tid)
    assert t.status == "OPEN"
    assert t.entry_price == pytest.approx(100.0)  # NOT overwritten to 104
    assert t.pnl is None


@pytest.mark.asyncio
async def test_zero_qty_exit_fill_leaves_open(db):
    ex, trades, tid = await _open(db)
    await ex.handle_fill(_fill(100.0, side="BUY"), signal_price=100.0)
    await ex.handle_fill(_fill(104.0, side="SELL", qty=0), signal_price=None)
    t = await trades.get(tid)
    assert t.status == "OPEN"  # a 0-qty fill never closes
    assert t.pnl is None


@pytest.mark.asyncio
async def test_live_submit_blocked_when_kill_flag_active(db, monkeypatch, tmp_path):
    """P.91 — the kill flag is gate 5 of the ONE LiveTradingLock evaluator
    every LIVE submit consults (it used to be a separate file re-read that
    failed OPEN on a read error). A real lock with an active kill flag on
    disk — and every other gate passing — still refuses the order."""
    from app.modules.executor import live_trading_lock as ltl
    from datetime import UTC, datetime, timedelta

    monkeypatch.setattr(ltl, "KILL_FLAG", tmp_path / "kill.flag")
    monkeypatch.setattr(ltl, "UNLOCK_FLAG", tmp_path / "unlock.flag")
    monkeypatch.setattr(ltl, "QUIZ_FLAG", tmp_path / "quiz.flag")
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "1")
    ltl.LiveTradingLock.write_unlock_flag()
    ltl.LiveTradingLock.write_quiz_completed()
    ltl.LiveTradingLock.write_kill_flag(
        until=datetime.now(UTC) + timedelta(days=7), tier="KILL_7D",
    )
    lock = ltl.LiveTradingLock(
        key_verified=lambda: {"at": "x", "key_last4": "1234"},
        account_check=lambda: (True, "ACTIVE"),
    )
    alpaca = _Alpaca(venue="live")
    ex = PaperExecutor(alpaca=alpaca, trades=TradesRepo(db),
                       slippage=SlippageRepo(db), mode="LIVE", live_lock=lock)
    res = await ex.submit(_plan(), signal_score=0.5, signal_tags=["t"])
    assert res is None          # refused
    assert alpaca.submitted == 0  # no order reached the broker
    assert any("kill flag" in r.lower() for r in ex.last_block_reasons)


@pytest.mark.asyncio
async def test_live_submit_allowed_when_all_six_gates_pass(db, monkeypatch, tmp_path):
    from app.modules.executor import live_trading_lock as ltl

    monkeypatch.setattr(ltl, "KILL_FLAG", tmp_path / "kill.flag")
    monkeypatch.setattr(ltl, "UNLOCK_FLAG", tmp_path / "unlock.flag")
    monkeypatch.setattr(ltl, "QUIZ_FLAG", tmp_path / "quiz.flag")
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "1")
    ltl.LiveTradingLock.write_unlock_flag()
    ltl.LiveTradingLock.write_quiz_completed()
    lock = ltl.LiveTradingLock(
        key_verified=lambda: {"at": "x", "key_last4": "1234"},
        account_check=lambda: (True, "ACTIVE"),
    )
    alpaca = _Alpaca(venue="live")
    ex = PaperExecutor(alpaca=alpaca, trades=TradesRepo(db),
                       slippage=SlippageRepo(db), mode="LIVE", live_lock=lock)
    res = await ex.submit(_plan(), signal_score=0.5, signal_tags=["t"])
    assert res is not None
    assert alpaca.submitted == 1
    assert ex.last_block_reasons == []
