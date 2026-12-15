"""P.89 — the phantom-close bug class, pinned dead.

Live incident (Aug 13 2026): rows 148 (CLSK) + 152 (LUNR) were marked
CLOSED/MAX_HOLD with estimated pnl, but the broker NEVER received a
sell — the positions sat naked for 9-14 days and LUNR ate a −13.9%
overnight gap (the operator's −$2,285 morning). Four fixes pinned here:

  1. paper.close() fails LOUD: broker close rejected twice (after a
     leg-cancel retry) → row stays OPEN, returns False. Never again a
     CLOSED row without a broker order.
  2. Max-hold enforcement is restart-proof: a DB sweep covers OPEN
     trades no in-memory slot tracks (refs die on every keep-alive
     relaunch — a QQQ trade sat 3 days past its 2h20m horizon).
  3. Reconciler Direction-3: a broker-held position behind a closed
     book row (our own entry, no sell after it) is RE-ADOPTED.
  4. Orders carry a per-install identity (tra-<instance8>-) so shared-
     account activity is attributable per system.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.db.repos.slippage_repo import SlippageRepo
from app.db.repos.trades_repo import TradesRepo
from app.modules.executor.paper import PaperExecutor
from app.modules.executor.reconciler import Reconciler, _origin_label
from app.modules.risk.sizing import OrderPlan
from app.modules.strategies.orchestrator import StrategyOrchestrator


def _plan(symbol="AAPL", side="BUY", qty=10):
    return OrderPlan(
        symbol=symbol, side=side, qty=qty, entry_price=100.0,
        stop_price=98.0, target_price=104.0, stop_limit_price=97.9,
        max_hold_seconds=3600, price_tier="MID", atr_stop_mult=1.5,
        atr_target_mult=3.0, hold_mult=1.0, binding_cap="risk",
    )


class _SubmitOkAlpaca:
    """Accepts the bracket; close_position behavior is configurable."""

    def __init__(self, *, close_raises=0):
        self.close_raises = close_raises
        self.close_calls = 0
        self.canceled: list[str] = []

    async def submit_bracket(self, req):
        return SimpleNamespace(
            id="ord-1",
            legs=[SimpleNamespace(id="leg-tp", order_type="limit"),
                  SimpleNamespace(id="leg-sl", order_type="stop")],
        )

    # P.90 A3 — PAPER submits pass through the paper-ceilings gate, which
    # fail-safes on a broken account read; serve an equity large enough
    # that the fixtures' positions clear the 10%-per-position ceiling.
    async def get_account(self):
        return SimpleNamespace(equity=10_000_000.0)

    async def close_position(self, symbol, qty=None):
        self.close_calls += 1
        if self.close_calls <= self.close_raises:
            raise RuntimeError(
                '{"code":40310000,"message":"insufficient qty available"}'
            )
        return SimpleNamespace(id="close-1", filled_avg_price=101.5)

    async def cancel_order(self, order_id):
        self.canceled.append(order_id)

    async def get_quote(self, symbol):
        return None


async def _open_entered_trade(db, alpaca):
    trades = TradesRepo(db)
    ex = PaperExecutor(
        alpaca=alpaca, trades=trades,
        slippage=SlippageRepo(db), mode="PAPER",
    )
    res = await ex.submit(_plan(), signal_score=0.7, signal_tags=["t"])
    assert res is not None
    # Simulate the entry fill having landed (row genuinely ENTERED).
    await trades.update_fields(res.trade_id, sm_state="ENTERED")
    return ex, trades, res.trade_id


# ───────────── 1. close() fails loud instead of phantom-closing ─────────────


@pytest.mark.asyncio
async def test_close_rejected_twice_keeps_row_open(db):
    alpaca = _SubmitOkAlpaca(close_raises=99)  # every close attempt fails
    ex, trades, tid = await _open_entered_trade(db, alpaca)

    ok = await ex.close(tid, reason="MAX_HOLD")

    assert ok is False
    row = await trades.get(tid)
    assert row.status == "OPEN"          # NEVER a phantom close
    assert row.pnl is None
    # The retry path canceled the trade's own orders first.
    assert alpaca.canceled


@pytest.mark.asyncio
async def test_close_rejected_once_retries_after_leg_cancel_and_closes(db):
    alpaca = _SubmitOkAlpaca(close_raises=1)  # first attempt fails
    ex, trades, tid = await _open_entered_trade(db, alpaca)

    ok = await ex.close(tid, reason="MAX_HOLD")

    assert ok is True
    row = await trades.get(tid)
    assert row.status == "CLOSED"
    assert row.exit_price == pytest.approx(101.5)
    assert alpaca.canceled                # legs released before retry
    assert alpaca.close_calls == 2


@pytest.mark.asyncio
async def test_close_success_path_unchanged(db):
    alpaca = _SubmitOkAlpaca(close_raises=0)
    ex, trades, tid = await _open_entered_trade(db, alpaca)

    ok = await ex.close(tid, reason="MAX_HOLD")

    assert ok is True
    row = await trades.get(tid)
    assert row.status == "CLOSED"
    assert row.pnl == pytest.approx((101.5 - 100.0) * 10)


# ───────────── 2. restart-proof max-hold sweep (DB-driven) ─────────────


class _CloseRecorder:
    def __init__(self, result=True):
        self.calls: list[tuple[int, str]] = []
        self.result = result

    async def __call__(self, tid, *, reason):
        self.calls.append((tid, reason))
        return self.result


def _sweep_self(rows, closer):
    return SimpleNamespace(
        executor=SimpleNamespace(
            trades=SimpleNamespace(
                list_open=_async_return(rows),
            ),
            close=closer,
        ),
        audit=None,
    )


def _async_return(value):
    async def _f(*a, **k):
        return value
    return _f


def _row(tid=1, *, age_s, max_hold_s=3600, symbol="QQQ"):
    return SimpleNamespace(
        id=tid, symbol=symbol, status="OPEN",
        max_hold_seconds=max_hold_s,
        entry_time=datetime.now(UTC).replace(tzinfo=None)
        - timedelta(seconds=age_s),
    )


@pytest.mark.asyncio
async def test_sweep_closes_db_open_trade_no_slot_tracks():
    closer = _CloseRecorder()
    fake = _sweep_self([_row(7, age_s=8000, max_hold_s=3600)], closer)

    await StrategyOrchestrator._sweep_max_hold_from_db(fake)

    assert closer.calls == [(7, "MAX_HOLD")]


@pytest.mark.asyncio
async def test_sweep_skips_trades_inside_horizon():
    closer = _CloseRecorder()
    fake = _sweep_self([_row(8, age_s=100, max_hold_s=3600)], closer)

    await StrategyOrchestrator._sweep_max_hold_from_db(fake)

    assert closer.calls == []


@pytest.mark.asyncio
async def test_sweep_audits_when_close_refuses():
    closer = _CloseRecorder(result=False)
    audit_rows = []

    class _Audit:
        async def record(self, *, action, user="system", payload=None):
            audit_rows.append((action, payload or {}))

    fake = _sweep_self([_row(9, age_s=8000)], closer)
    fake.audit = _Audit()

    # P.99 INC-1 — the first refused sweep only warns (a leg cancel settles
    # asynchronously and the next sweep normally closes); the alarm fires when
    # the next sweep is refused too.
    await StrategyOrchestrator._sweep_max_hold_from_db(fake)
    assert closer.calls == [(9, "MAX_HOLD")]
    assert "TRADE_CLOSE_FAILED" not in [a for a, _ in audit_rows]

    await StrategyOrchestrator._sweep_max_hold_from_db(fake)
    assert closer.calls == [(9, "MAX_HOLD")] * 2
    assert ("TRADE_CLOSE_FAILED" in [a for a, _ in audit_rows])


@pytest.mark.asyncio
async def test_close_refused_benign_race_emits_no_alarm():
    """closer→False because ANOTHER path (a stop/target fill) already
    closed the row between fetch and call — no error, no audit row."""
    closer = _CloseRecorder(result=False)
    audit_rows = []

    class _Audit:
        async def record(self, *, action, user="system", payload=None):
            audit_rows.append(action)

    row = _row(11, age_s=8000)
    closed_now = SimpleNamespace(id=11, status="CLOSED")
    fake = _sweep_self([row], closer)
    fake.executor.trades.get = _async_return(closed_now)
    fake.audit = _Audit()

    await StrategyOrchestrator._sweep_max_hold_from_db(fake)

    assert closer.calls == [(11, "MAX_HOLD")]
    assert audit_rows == []


@pytest.mark.asyncio
async def test_close_refused_audit_rate_limited_retry_not():
    """A genuinely stuck close retries EVERY sweep but audits only once
    per rate-limit window (the tick cadence would otherwise write
    thousands of hash-chained audit rows per day)."""
    closer = _CloseRecorder(result=False)
    audit_rows = []

    class _Audit:
        async def record(self, *, action, user="system", payload=None):
            audit_rows.append(action)

    row = _row(12, age_s=8000)
    fake = _sweep_self([row], closer)
    fake.executor.trades.get = _async_return(row)  # still OPEN
    fake.audit = _Audit()

    await StrategyOrchestrator._sweep_max_hold_from_db(fake)
    await StrategyOrchestrator._sweep_max_hold_from_db(fake)
    await StrategyOrchestrator._sweep_max_hold_from_db(fake)

    assert closer.calls == [(12, "MAX_HOLD")] * 3  # retry every sweep
    assert audit_rows.count("TRADE_CLOSE_FAILED") == 1  # alarm once


# ───────────── 3. reconciler re-adopts broker-held orphans ─────────────


class _Alpaca3:
    def __init__(self, *, orders=(), positions=()):
        self.orders = list(orders)
        self.positions = list(positions)

    async def list_orders(self, *, status="all", limit=200):
        return list(self.orders)

    async def list_positions(self):
        return list(self.positions)

    async def get_quote(self, symbol):
        return None


def _entry_order(oid, *, symbol, qty, filled_at):
    return SimpleNamespace(
        id=oid, symbol=symbol, side="BUY", qty=qty, status="filled",
        order_type="market", filled_avg_price=13.88, filled_at=filled_at,
        submitted_at=filled_at, legs=[], client_order_id="tra-abcd1234-x",
    )


def _sell_order(oid, *, symbol, qty, filled_at):
    return SimpleNamespace(
        id=oid, symbol=symbol, side="SELL", qty=qty, status="filled",
        order_type="market", filled_avg_price=14.0, filled_at=filled_at,
        submitted_at=filled_at, legs=[], client_order_id="tra-abcd1234-y",
    )


async def _closed_phantom_row(db, *, symbol="LUNR", qty=1055,
                              order_id="ord-lunr", entry_time=None):
    trades = TradesRepo(db)
    ex = PaperExecutor(
        alpaca=_SubmitOkAlpaca(), trades=trades,
        slippage=SlippageRepo(db), mode="PAPER",
    )
    res = await ex.submit(
        _plan(symbol, "BUY", qty), signal_score=0.7, signal_tags=["t"]
    )
    await trades.update_fields(
        res.trade_id,
        alpaca_order_id=order_id,
        sm_state="CLOSED",
        status="CLOSED",
        reason="MAX_HOLD",
        pnl=112.96,
        exit_price=14.0,
        exit_time=datetime.now(UTC).replace(tzinfo=None),
        # Align the row's entry with the fake broker order's fill time
        # (in production these always match — the entry IS the fill).
        entry_time=(
            entry_time.replace(tzinfo=None)
            if entry_time is not None
            else datetime.now(UTC).replace(tzinfo=None)
        ),
    )
    return trades, res.trade_id


@pytest.mark.asyncio
async def test_broker_held_behind_closed_row_is_readopted(db):
    trades, tid = await _closed_phantom_row(db)
    entry_at = datetime.now(UTC) - timedelta(days=2)
    alpaca = _Alpaca3(
        orders=[_entry_order("ord-lunr", symbol="LUNR", qty=1055,
                             filled_at=entry_at)],
        positions=[SimpleNamespace(symbol="LUNR", qty=1055)],
    )
    audit = _AuditRec()

    out = await Reconciler(
        alpaca=alpaca, trades=trades, audit_logger=audit
    ).run_once()

    assert out["readopted"] == 1
    row = await trades.get(tid)
    assert row.status == "OPEN"
    assert row.pnl is None
    assert "RECONCILED_ORPHAN_READOPTED" in audit.actions()


@pytest.mark.asyncio
async def test_position_with_later_sell_is_not_adopted(db):
    """A filled sell after our entry means the live position may be
    another install's re-entry on the shared account — hands off."""
    entry_at = datetime.now(UTC) - timedelta(days=2)
    trades, tid = await _closed_phantom_row(db, entry_time=entry_at)
    alpaca = _Alpaca3(
        orders=[
            _entry_order("ord-lunr", symbol="LUNR", qty=1055,
                         filled_at=entry_at),
            _sell_order("ord-sell", symbol="LUNR", qty=1055,
                        filled_at=entry_at + timedelta(hours=1)),
        ],
        positions=[SimpleNamespace(symbol="LUNR", qty=1055)],
    )
    out = await Reconciler(
        alpaca=alpaca, trades=trades, audit_logger=_AuditRec()
    ).run_once()

    assert out["readopted"] == 0
    row = await trades.get(tid)
    assert row.status == "CLOSED"


@pytest.mark.asyncio
async def test_qty_mismatch_is_not_adopted(db):
    trades, tid = await _closed_phantom_row(db, qty=1055)
    entry_at = datetime.now(UTC) - timedelta(days=2)
    alpaca = _Alpaca3(
        orders=[_entry_order("ord-lunr", symbol="LUNR", qty=1055,
                             filled_at=entry_at)],
        positions=[SimpleNamespace(symbol="LUNR", qty=500)],  # foreign size
    )
    out = await Reconciler(
        alpaca=alpaca, trades=trades, audit_logger=_AuditRec()
    ).run_once()

    assert out["readopted"] == 0
    assert (await trades.get(tid)).status == "CLOSED"


class _AuditRec:
    def __init__(self):
        self.rows: list[tuple[str, dict]] = []

    async def record(self, *, action, user="system", payload=None):
        self.rows.append((action, payload or {}))

    def actions(self):
        return [a for a, _ in self.rows]


# ───────────── 4. per-system order attribution ─────────────


def test_origin_label_parses_instance_stamp():
    assert _origin_label("tra-ab12cd34-deadbeef") == "TRA-ab12cd34"
    assert _origin_label("bot-0123456789abcdef") == (
        "TRA install (unlabeled, pre-p48.2)"
    )
    assert _origin_label("spread-abc") == (
        "TRA install (unlabeled, pre-p48.2)"
    )
    assert _origin_label(None) == "non-TRA / manual"
    assert _origin_label("my-manual-order") == "non-TRA / manual"


def test_instance_tag_is_8_hex_chars():
    from app.modules.market_data.alpaca_client import _instance_tag

    tag = _instance_tag()
    assert len(tag) == 8
    # Round-trips through the origin parser.
    assert _origin_label(f"tra-{tag}-abc123") == f"TRA-{tag}"
