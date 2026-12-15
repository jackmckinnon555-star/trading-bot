"""P.90 Batch 2 — money safety on the SHARED paper account.

A3 — PAPER position ceilings (`PaperExecutor._paper_ceilings_block`):
    PAPER previously had NO notional caps (`_live_ceilings_block` is
    LIVE-only) — the live DB shows a $93k AAPL position on a $90k
    account. Three caps now bind, all fail-SAFE.

A4 — own-book scoping of the breaker numerator + the kill switch:
    June 24 2026 the breaker summed ALL account positions' unrealized_pl
    and a FOREIGN −$9.2k open loss (this bot held zero positions)
    tripped KILL_24H + KILL_7D and wrote a 7-day lockout; the kill
    switch then flattened the whole account. Only OUR book counts now.

C1 — the breaker charges TODAY's unrealized DELTA per own position
    (session-open marks), not each position's lifetime open P/L.

C2 — a PARTIAL entry fill corrects the row's qty to the broker's
    cumulative filled amount (both the stream path and the reconciler
    recovery path).
"""
from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.db.repos.slippage_repo import SlippageRepo
from app.db.repos.trades_repo import TradesRepo
from app.modules.executor.kill_switch import KillSwitch
from app.modules.executor.paper import PaperExecutor
from app.modules.executor.reconciler import Reconciler
from app.modules.market_data.models import Fill
from app.modules.risk.daily_loss_breaker import (
    own_book_unrealized,
    session_unrealized_delta,
)
from app.modules.risk.sizing import OrderPlan


def _pos(symbol, upl):
    return SimpleNamespace(symbol=symbol, unrealized_pl=upl)


# ───────────────────────── A4 — breaker own-book scoping ─────────────────────


def test_foreign_only_loss_is_invisible_to_the_breaker():
    """The June-24 incident: −$9.2k of OTHER installs' unrealized while
    this bot held ZERO positions must contribute exactly 0."""
    positions = [_pos("SPY", -6200.0), _pos("AAPL", -3000.0)]
    own = own_book_unrealized(positions, own_symbols=set())
    assert own == {}
    assert session_unrealized_delta(own, marks={}) == 0.0


def test_own_loss_still_counts():
    positions = [_pos("SPY", -6200.0), _pos("QQQ", -150.0)]
    own = own_book_unrealized(positions, own_symbols={"QQQ"})
    assert own == {"QQQ": -150.0}
    assert session_unrealized_delta(own, marks={}) == pytest.approx(-150.0)


def test_same_symbol_positions_sum():
    positions = [_pos("QQQ", -100.0), _pos("QQQ", -50.0)]
    own = own_book_unrealized(positions, own_symbols={"QQQ"})
    assert own == {"QQQ": -150.0}


def test_missing_unrealized_field_reads_zero():
    positions = [SimpleNamespace(symbol="QQQ", unrealized_pl=None)]
    own = own_book_unrealized(positions, own_symbols={"QQQ"})
    assert own == {"QQQ": 0.0}


# ───────────────────────── C1 — session-delta math ───────────────────────────


def test_multiday_position_charges_only_todays_delta():
    """A position carried in at −$3,000 that drifts to −$3,200 today
    contributes −$200 to TODAY's budget, not −$3,200."""
    own = {"QQQ": -3200.0}
    assert session_unrealized_delta(own, marks={"QQQ": -3000.0}) == (
        pytest.approx(-200.0)
    )


def test_position_opened_today_counts_in_full():
    own = {"LUNR": -450.0}
    assert session_unrealized_delta(own, marks={}) == pytest.approx(-450.0)


def test_intraday_recovery_reads_positive():
    own = {"QQQ": -2800.0}
    assert session_unrealized_delta(own, marks={"QQQ": -3000.0}) == (
        pytest.approx(200.0)
    )


# ───────────────────────── A4 — kill switch scoping ──────────────────────────


class _KillAlpaca:
    """Shared-account broker: our QQQ rows + a foreign SPY position, plus
    one our-stamped order and one foreign order."""

    def __init__(self):
        self.closed: list[tuple[str, int | None]] = []
        self.canceled: list[str] = []
        self.close_all_calls = 0
        self.cancel_all_calls = 0
        self.positions = [_pos("QQQ", -100.0), _pos("SPY", -9200.0)]

    async def list_orders(self, *, status="all", limit=200):
        return [
            SimpleNamespace(
                id="o-ours", symbol="QQQ",
                client_order_id="tra-abcd1234-deadbeef",
            ),
            SimpleNamespace(
                id="o-foreign", symbol="SPY",
                client_order_id="tra-zzzz9999-cafebabe",
            ),
        ]

    async def cancel_order(self, order_id):
        self.canceled.append(order_id)

    async def close_position(self, symbol, qty=None):
        self.closed.append((symbol, qty))
        # Once closed, our position is gone from the account view.
        self.positions = [p for p in self.positions if p.symbol != symbol]

    async def close_all_positions(self, cancel_orders=True):
        self.close_all_calls += 1
        out = list(self.positions)
        self.positions = []
        return out

    async def cancel_all_orders(self):
        self.cancel_all_calls += 1
        return 2

    async def list_positions(self):
        return list(self.positions)


class _OpenRowsRepo:
    def __init__(self, rows):
        self._rows = rows

    async def list_open(self, *, source=None):  # P.91 C9 — accepts source=
        return list(self._rows)


@pytest.mark.asyncio
async def test_scoped_kill_closes_own_rows_only_with_qty():
    alpaca = _KillAlpaca()
    ks = KillSwitch(
        alpaca=alpaca,
        trades_repo=_OpenRowsRepo([SimpleNamespace(symbol="QQQ", qty=7)]),
    )
    ks._instance_tag = lambda: "abcd1234"  # type: ignore[method-assign]
    out = await ks.engage(reason="TEST")
    # Our QQQ row closed with ITS OWN qty; the foreign SPY untouched.
    assert alpaca.closed == [("QQQ", 7)]
    assert alpaca.close_all_calls == 0
    assert alpaca.cancel_all_calls == 0
    # Only our stamped/own-symbol order canceled.
    assert alpaca.canceled == ["o-ours"]
    assert out["positions_closed"] == 1
    assert ks.killed is True


@pytest.mark.asyncio
async def test_scoped_kill_verify_ignores_foreign_positions():
    """The verify pass must not retry-close because a FOREIGN position
    still exists on the shared account."""
    alpaca = _KillAlpaca()
    ks = KillSwitch(
        alpaca=alpaca,
        trades_repo=_OpenRowsRepo([SimpleNamespace(symbol="QQQ", qty=7)]),
    )
    ks._instance_tag = lambda: "abcd1234"  # type: ignore[method-assign]
    out = await ks.engage(reason="TEST")
    # SPY remains at the broker but is none of our business: no retry.
    assert out["retries"] == 0
    assert any(p.symbol == "SPY" for p in alpaca.positions)


@pytest.mark.asyncio
async def test_legacy_no_repo_keeps_account_wide_behavior():
    """Own-account installs (no trades_repo) keep the original
    account-wide flatten — correct when the account is all ours."""
    alpaca = _KillAlpaca()
    ks = KillSwitch(alpaca=alpaca)  # no trades_repo
    await ks.engage(reason="TEST")
    assert alpaca.close_all_calls >= 1
    assert alpaca.cancel_all_calls == 1
    assert alpaca.closed == []  # never per-symbol in legacy mode


@pytest.mark.asyncio
async def test_own_book_read_error_never_flattens_the_account():
    """A failed book read on a SHARED account must NOT degrade to an
    account-wide flatten (that would kill other installs' positions)."""

    class _BrokenRepo:
        async def list_open(self, *, source=None):
            raise RuntimeError("db locked")

    alpaca = _KillAlpaca()
    ks = KillSwitch(alpaca=alpaca, trades_repo=_BrokenRepo())
    ks._instance_tag = lambda: "abcd1234"  # type: ignore[method-assign]
    out = await ks.engage(reason="TEST")
    assert alpaca.close_all_calls == 0
    assert alpaca.closed == []
    assert out["positions_closed"] == 0
    assert ks.killed is True  # the kill STATE still engages


# ───────────────────────── A3 — PAPER position ceilings ──────────────────────


def _ceiling_plan(*, qty, entry=100.0):
    return SimpleNamespace(
        symbol="AAPL", side="BUY", qty=qty, entry_price=entry,
        stop_price=entry * 0.98, target_price=entry * 1.04,
        stop_limit_price=entry * 0.979,
    )


def _paper_executor(*, equity=100_000.0, open_rows=(), account_raises=False):
    async def _get_account():
        if account_raises:
            raise RuntimeError("broker down")
        return SimpleNamespace(equity=equity)

    alpaca = SimpleNamespace(get_account=_get_account)
    trades = _OpenRowsRepo(list(open_rows))
    return PaperExecutor(
        alpaca=alpaca, trades=trades, slippage=None, mode="PAPER"
    )


@pytest.mark.asyncio
async def test_paper_blocks_oversized_position():
    """The live-DB incident class: a single position worth 103% of
    equity. Cap = 10% of equity."""
    ex = _paper_executor(equity=90_000.0)
    fails = await ex._paper_ceilings_block(_ceiling_plan(qty=930, entry=100.0))
    assert fails is not None
    assert any(f.startswith("position_value:") for f in fails)


@pytest.mark.asyncio
async def test_paper_blocks_concurrent_cap():
    rows = [SimpleNamespace(symbol=f"S{i}", qty=1, entry_price=10.0)
            for i in range(5)]
    ex = _paper_executor(equity=100_000.0, open_rows=rows)
    fails = await ex._paper_ceilings_block(_ceiling_plan(qty=10))
    assert fails is not None
    assert any(f.startswith("concurrent:") for f in fails)


@pytest.mark.asyncio
async def test_paper_blocks_exposure_ratio():
    """Own notional + the new order must stay ≤ 1× equity."""
    rows = [
        SimpleNamespace(symbol="A", qty=300, entry_price=200.0),  # 60k
        SimpleNamespace(symbol="B", qty=350, entry_price=100.0),  # 35k
    ]
    ex = _paper_executor(equity=100_000.0, open_rows=rows)
    # New 9k order: passes per-position (≤10k) but 60+35+9=104k > 100k.
    fails = await ex._paper_ceilings_block(_ceiling_plan(qty=90, entry=100.0))
    assert fails is not None
    assert any(f.startswith("exposure:") for f in fails)


@pytest.mark.asyncio
async def test_paper_within_caps_allows():
    ex = _paper_executor(equity=100_000.0)
    assert await ex._paper_ceilings_block(
        _ceiling_plan(qty=50, entry=100.0)
    ) is None


@pytest.mark.asyncio
async def test_paper_account_read_failure_blocks():
    """Fail-SAFE: a broker read error blocks the order (never adds
    exposure blind)."""
    ex = _paper_executor(account_raises=True)
    fails = await ex._paper_ceilings_block(_ceiling_plan(qty=10))
    assert fails is not None
    assert any(f.startswith("account_read_failed:") for f in fails)


@pytest.mark.asyncio
async def test_foreign_positions_do_not_consume_paper_exposure():
    """Scoping is to OUR book: exposure counts our open rows, not the
    shared account's foreign positions (which we can't see here at all —
    the gate reads trades.list_open, not list_positions)."""
    ex = _paper_executor(equity=100_000.0, open_rows=[])
    # 9.5k order on an empty own book passes even though (hypothetically)
    # the shared account carries $500k of foreign positions.
    assert await ex._paper_ceilings_block(
        _ceiling_plan(qty=95, entry=100.0)
    ) is None


# ───────────────────────── C2 — partial entry fill ───────────────────────────


class _C2Alpaca:
    async def submit_bracket(self, req):
        return SimpleNamespace(id="ord-c2", legs=[])

    async def get_account(self):
        return SimpleNamespace(equity=10_000_000.0)


def _c2_plan(qty=1000):
    return OrderPlan(
        symbol="AAPL", side="BUY", qty=qty, entry_price=100.0,
        stop_price=98.0, target_price=104.0, stop_limit_price=97.9,
        max_hold_seconds=3600, price_tier="MID", atr_stop_mult=1.5,
        atr_target_mult=3.0, hold_mult=1.0, binding_cap="risk",
    )


@pytest.mark.asyncio
async def test_stream_partial_entry_corrects_row_qty(db):
    """A 300-of-1000 entry fill must persist qty=300, not the intended
    1000 (the old row overstated every downstream P&L number 3.3×)."""
    trades = TradesRepo(db)
    ex = PaperExecutor(
        alpaca=_C2Alpaca(), trades=trades, slippage=SlippageRepo(db),
        mode="PAPER",
    )
    res = await ex.submit(_c2_plan(), signal_score=0.7, signal_tags=[])
    assert res is not None
    await ex.handle_fill(signal_price=100.0, fill=Fill(
        order_id="ord-c2", client_order_id="x", symbol="AAPL", side="BUY",
        qty=300, price=100.5, ts=datetime.now(UTC), order_filled_qty=300,
    ))
    t = await trades.get(res.trade_id)
    assert t.qty == 300
    assert t.sm_state == "ENTERED"
    assert t.entry_price == pytest.approx(100.5)


@pytest.mark.asyncio
async def test_stream_full_fill_keeps_qty(db):
    trades = TradesRepo(db)
    ex = PaperExecutor(
        alpaca=_C2Alpaca(), trades=trades, slippage=SlippageRepo(db),
        mode="PAPER",
    )
    res = await ex.submit(_c2_plan(qty=100), signal_score=0.7, signal_tags=[])
    assert res is not None
    await ex.handle_fill(signal_price=100.0, fill=Fill(
        order_id="ord-c2", client_order_id="x", symbol="AAPL", side="BUY",
        qty=100, price=100.5, ts=datetime.now(UTC), order_filled_qty=100,
    ))
    t = await trades.get(res.trade_id)
    assert t.qty == 100


@pytest.mark.asyncio
async def test_stream_legacy_fill_without_cumulative_qty_keeps_row(db):
    """A Fill lacking order_filled_qty (older mapping / DEMO broker) must
    never zero or alter the row's qty."""
    trades = TradesRepo(db)
    ex = PaperExecutor(
        alpaca=_C2Alpaca(), trades=trades, slippage=SlippageRepo(db),
        mode="PAPER",
    )
    res = await ex.submit(_c2_plan(qty=100), signal_score=0.7, signal_tags=[])
    assert res is not None
    await ex.handle_fill(signal_price=100.0, fill=Fill(
        order_id="ord-c2", client_order_id="x", symbol="AAPL", side="BUY",
        qty=100, price=100.5, ts=datetime.now(UTC), order_filled_qty=None,
    ))
    t = await trades.get(res.trade_id)
    assert t.qty == 100


@pytest.mark.asyncio
async def test_reconciler_entry_recovery_corrects_partial_qty(db):
    """The REST recovery path (dead stream): the broker order shows
    filled_qty=300 of an intended 1000 → the row is corrected too."""
    trades = TradesRepo(db)
    ex = PaperExecutor(
        alpaca=_C2Alpaca(), trades=trades, slippage=SlippageRepo(db),
        mode="PAPER",
    )
    res = await ex.submit(_c2_plan(), signal_score=0.7, signal_tags=[])
    assert res is not None

    filled_at = datetime(2026, 8, 13, 14, 0, tzinfo=UTC)
    own_order = SimpleNamespace(
        id="ord-c2", symbol="AAPL", side="BUY", qty=1000, status="filled",
        order_type="market", filled_avg_price=100.4, filled_at=filled_at,
        submitted_at=filled_at, filled_qty=300, legs=[],
    )

    class _RecAlpaca:
        async def list_orders(self, *, status="all", limit=200):
            return [own_order]

        async def list_positions(self):
            return [SimpleNamespace(symbol="AAPL", qty=300)]

        async def get_quote(self, symbol):
            return None

    out = await Reconciler(alpaca=_RecAlpaca(), trades=trades).run_once()
    assert out["entry_fills"] == 1
    t = await trades.get(res.trade_id)
    assert t.qty == 300
    assert t.sm_state == "ENTERED"
    assert t.entry_price == pytest.approx(100.4)


# ───────────────── P.89 gap — production coid carries the tra- stamp ─────────


@pytest.mark.asyncio
async def test_submit_stamps_instance_attributed_coid(db):
    """The P.89 attribution stamp never fired on the production path
    (submit built a bot-… coid before alpaca_client's tra- fallback
    could apply). Every submitted bracket must now carry
    tra-<instance8>- so kill-scoping and origin labeling can identify
    our own orders on the shared account."""
    captured = {}

    class _CoidAlpaca:
        async def submit_bracket(self, req):
            captured["coid"] = req.client_order_id
            return SimpleNamespace(id="ord-coid", legs=[])

        async def get_account(self):
            return SimpleNamespace(equity=10_000_000.0)

    trades = TradesRepo(db)
    ex = PaperExecutor(
        alpaca=_CoidAlpaca(), trades=trades, slippage=SlippageRepo(db),
        mode="PAPER",
    )
    res = await ex.submit(_c2_plan(qty=10), signal_score=0.7, signal_tags=[])
    assert res is not None
    coid = captured["coid"]
    assert coid.startswith("tra-")
    # tra-<8 hex chars>-<12 hex chars>
    parts = coid.split("-")
    assert len(parts) == 3
    assert len(parts[1]) == 8
    assert len(parts[2]) == 12
