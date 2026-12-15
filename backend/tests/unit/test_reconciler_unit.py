"""P.72 audit — Reconciler.run_once() orchestration-level unit coverage.

The existing reconciler tests (test_resolve_exit_price.py,
test_paper_close_computes_pnl.py) pin the P.56/P.57/P.71 *pricing* paths:
exit-price resolution, estimated marks, one-sided-quote rejection, and the
never-filled guards. What they do NOT cover is the run_once() control flow
itself, which this file pins:

  * Direction 1 (Alpaca → DB): a filled broker order with no local row is
    ingested as a RECONCILED_FROM_ALPACA trade; re-running is idempotent on
    `alpaca_order_id` (both the get_by snapshot skip AND the UNIQUE-index
    race-absorption path); non-filled / partially-reported orders are skipped.
  * Broker errors: list_orders / list_positions failures short-circuit with
    errors=1 and MUST NOT mutate state — in particular a positions read error
    must not be treated as "empty book" (which would orphan-close every open
    trade), and work committed by a previous successful pass survives.
  * Qty drift: Direction 2 keys on SYMBOL presence only — a live position
    with a different qty than the local row is left untouched (documents the
    current "partials are noisy" contract).
  * Broadcaster contract: broadcaster=None is tolerated at both publish
    sites (cancel + close) in a single mixed pass, and a real broadcaster
    receives the TRADES payloads.
  * Short-side pnl sign on the orphan-close path (sign=-1 branch), including
    close-side matching (a SELL entry closes on a BUY fill, not a SELL one).
  * No kill/pause gate: reconciliation is read-repair, not trading — it is
    intentionally ungated. The canary test forces a conscious decision if
    someone later couples it to the kill switch.

NOTE (P.71/P.80): trades opened via PaperExecutor.submit stay
sm_state=PENDING_FILL; tests flip sm_state to ENTERED via
trades.update_fields for any trade that should be treated as filled. P.80
changed the never-filled contract: a PENDING row is CANCELED only on broker
EVIDENCE (its own order terminal with zero fill) — a row whose order is
missing from the list_orders window is left OPEN (see
test_p80_fill_sync.py for the full fill-sync matrix).
"""
from __future__ import annotations

import inspect
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.db.repos.slippage_repo import SlippageRepo
from app.db.repos.trades_repo import TradesRepo
from app.modules.executor.paper import PaperExecutor
from app.modules.executor.reconciler import Reconciler
from app.modules.risk.sizing import OrderPlan


def _naive_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


_FILLED_AT = datetime(2026, 7, 1, 15, 30)  # naive UTC, the DB convention


def _broker_fill(
    oid,
    *,
    symbol="NVDA",
    side="BUY",
    price=50.0,
    qty=7,
    status="filled",
    filled_at=_FILLED_AT,
):
    """Order shaped like AlpacaClient._map_order output: side is normalized
    to upper 'BUY'/'SELL' (the trades table CHECK constraint requires it)."""
    return SimpleNamespace(
        id=oid,
        symbol=symbol,
        side=side,
        status=status,
        filled_avg_price=price,
        filled_at=filled_at,
        submitted_at=_naive_now(),
        qty=qty,
        client_order_id="",
        legs=[],
    )


def _ours(order):
    """P.90 B3 — stamp an order with THIS install's tra- prefix so the
    own-order filter in _resolve_exit_price accepts it (modeling our own
    close order being recovered, not a foreign install's fill)."""
    from app.modules.market_data.alpaca_client import _instance_tag

    order.client_order_id = f"tra-{_instance_tag()}-cafebabe0001"
    return order


class _Alpaca:
    """Minimal broker fake covering the exact Reconciler surface."""

    def __init__(self, *, orders=(), positions=()):
        self.orders = list(orders)
        self.positions = list(positions)
        self.order_calls = 0
        self.position_calls = 0

    async def list_orders(self, *, status="all", limit=200):
        self.order_calls += 1
        return list(self.orders)

    async def list_positions(self):
        self.position_calls += 1
        return list(self.positions)

    async def get_quote(self, symbol):
        return None


class _SubmitAlpaca:
    """Broker for opening trades via PaperExecutor (submit only)."""

    def __init__(self, order_id):
        self._id = order_id

    async def submit_bracket(self, req):
        return SimpleNamespace(id=self._id, legs=[])

    # P.90 A3 — PAPER submits pass through the paper-ceilings gate,
    # which fail-safes (blocks) on a broken account read.
    async def get_account(self):
        return SimpleNamespace(equity=10_000_000.0)


class _Recorder:
    def __init__(self):
        self.published: list[tuple[str, dict]] = []

    def publish(self, topic, payload):
        self.published.append((topic, payload))


def _plan(symbol, side="BUY"):
    if side == "BUY":
        stop, target, stop_limit = 98.0, 104.0, 97.9
    else:  # a SELL bracket inverts: target < entry < stop
        stop, target, stop_limit = 102.0, 96.0, 102.1
    return OrderPlan(
        symbol=symbol, side=side, qty=10, entry_price=100.0,
        stop_price=stop, target_price=target, stop_limit_price=stop_limit,
        max_hold_seconds=3600, price_tier="MID", atr_stop_mult=1.5,
        atr_target_mult=3.0, hold_mult=1.0, binding_cap="risk",
    )


async def _open_trade(db, *, order_id, symbol, side="BUY", entered=True):
    trades = TradesRepo(db)
    ex = PaperExecutor(
        alpaca=_SubmitAlpaca(order_id), trades=trades,
        slippage=SlippageRepo(db), mode="PAPER",
    )
    res = await ex.submit(_plan(symbol, side), signal_score=0.7, signal_tags=["t"])
    assert res is not None
    if entered:
        # P.71 — simulate the entry fill; PENDING_FILL rows get CANCELED by
        # the never-filled guard instead of exercising the paths under test.
        await trades.update_fields(res.trade_id, sm_state="ENTERED")
    return trades, res.trade_id


async def _rows_with_order_id(trades, oid):
    return [
        t for t in await trades.list_recent(limit=500)
        if t.alpaca_order_id == oid
    ]


# ───────────────────────── no-op / Direction 1 ─────────────────────────


@pytest.mark.asyncio
async def test_empty_broker_empty_db_is_noop(db):
    """Nothing at the broker + nothing local → all-zero counts, errors=0,
    and no broadcast noise."""
    rec_bc = _Recorder()
    rec = Reconciler(alpaca=_Alpaca(), trades=TradesRepo(db), broadcaster=rec_bc)
    out = await rec.run_once()
    assert out == {"inserted": 0, "entry_fills": 0, "exits_closed": 0, "external_closed": 0, "canceled": 0, "readopted": 0, "orphaned_account_changed": 0, "errors": 0}
    assert rec_bc.published == []


@pytest.mark.asyncio
async def test_ingests_orphan_broker_fill_as_reconciled_row(db):
    """Direction 1: we submitted and crashed before persisting → the filled
    broker order is ingested as a full RECONCILED row (not OPEN, so it can
    never feed back into Direction 2's orphan-close loop)."""
    trades = TradesRepo(db)
    alpaca = _Alpaca(orders=[_broker_fill("ext-1", symbol="NVDA", side="BUY",
                                          price=52.5, qty=7)])
    out = await Reconciler(alpaca=alpaca, trades=trades).run_once()
    assert out["inserted"] == 1
    assert out["errors"] == 0

    row = await trades.get_by_alpaca_order_id("ext-1")
    assert row is not None
    assert row.symbol == "NVDA"
    assert row.side == "BUY"
    assert row.qty == 7
    assert row.entry_price == pytest.approx(52.5)
    assert row.entry_time == _FILLED_AT
    assert row.source == "RECONCILED"
    assert row.status == "RECONCILED"
    assert row.sm_state == "RECONCILED"
    assert row.reason == "RECONCILED_FROM_ALPACA"
    # Not OPEN → invisible to list_open (no orphan-close feedback loop).
    assert await trades.list_open() == []


@pytest.mark.asyncio
async def test_ingest_is_idempotent_across_runs(db):
    """Running the same broker snapshot twice inserts exactly once — the
    second pass dedupes on alpaca_order_id via get_by_alpaca_order_id."""
    trades = TradesRepo(db)
    alpaca = _Alpaca(orders=[_broker_fill("ext-2")])
    rec = Reconciler(alpaca=alpaca, trades=trades)

    first = await rec.run_once()
    second = await rec.run_once()

    assert first["inserted"] == 1
    assert second == {"inserted": 0, "entry_fills": 0, "exits_closed": 0, "external_closed": 0, "canceled": 0, "readopted": 0, "orphaned_account_changed": 0, "errors": 0}
    assert len(await _rows_with_order_id(trades, "ext-2")) == 1


@pytest.mark.asyncio
async def test_unique_race_on_insert_is_absorbed(db):
    """The stale-snapshot race: get_by_alpaca_order_id says 'no row' but the
    UNIQUE index already holds one. The IntegrityError is the documented
    expected path — absorbed, counted as neither inserted nor error, and the
    rest of the pass still runs."""

    class _BlindRepo(TradesRepo):
        async def get_by_alpaca_order_id(self, oid):
            return None  # lie: pretend the row is missing

    trades = TradesRepo(db)
    await trades.bulk_insert_reconciled([{
        "symbol": "NVDA", "side": "BUY", "entry_time": _FILLED_AT,
        "entry_price": 50.0, "qty": 7, "source": "RECONCILED",
        "status": "RECONCILED", "alpaca_order_id": "ext-race",
        "reason": "RECONCILED_FROM_ALPACA", "sm_state": "RECONCILED",
    }])

    alpaca = _Alpaca(orders=[_broker_fill("ext-race")])
    out = await Reconciler(alpaca=alpaca, trades=_BlindRepo(db)).run_once()
    assert out == {"inserted": 0, "entry_fills": 0, "exits_closed": 0, "external_closed": 0, "canceled": 0, "readopted": 0, "orphaned_account_changed": 0, "errors": 0}
    assert len(await _rows_with_order_id(trades, "ext-race")) == 1


@pytest.mark.asyncio
async def test_skips_unfilled_and_partially_reported_orders(db):
    """Direction 1 only ingests fully-filled orders: non-terminal statuses
    and rows missing filled_avg_price/filled_at are all skipped."""
    trades = TradesRepo(db)
    alpaca = _Alpaca(orders=[
        _broker_fill("o-new", status="new", price=None, filled_at=None),
        _broker_fill("o-part", status="partially_filled"),
        _broker_fill("o-no-ts", filled_at=None),
        _broker_fill("o-no-px", price=None),
    ])
    out = await Reconciler(alpaca=alpaca, trades=trades).run_once()
    assert out == {"inserted": 0, "entry_fills": 0, "exits_closed": 0, "external_closed": 0, "canceled": 0, "readopted": 0, "orphaned_account_changed": 0, "errors": 0}
    assert await trades.list_recent(limit=10) == []


# ───────────────────────── qty drift ─────────────────────────


@pytest.mark.asyncio
async def test_qty_drift_with_live_position_is_not_repaired(db):
    """A live broker position with a DIFFERENT qty than the local row (e.g.
    a partial external close: local says 10, broker holds 5) is left fully
    untouched — Direction 2 keys on symbol presence only. This pins the
    current contract; qty is NOT reconciled until the position goes flat."""
    trades, tid = await _open_trade(db, order_id="drift-1", symbol="AAPL")
    alpaca = _Alpaca(positions=[SimpleNamespace(symbol="AAPL", qty=5)])

    out = await Reconciler(alpaca=alpaca, trades=trades).run_once()
    assert out == {"inserted": 0, "entry_fills": 0, "exits_closed": 0, "external_closed": 0, "canceled": 0, "readopted": 0, "orphaned_account_changed": 0, "errors": 0}

    t = await trades.get(tid)
    assert t.status == "OPEN"
    assert t.sm_state == "ENTERED"
    assert t.qty == 10          # drift not repaired
    assert t.exit_time is None
    assert t.pnl is None


# ───────────────────────── broker errors ─────────────────────────


@pytest.mark.asyncio
async def test_list_orders_error_short_circuits_before_any_write(db):
    """list_orders failing aborts the pass with errors=1 BEFORE any write:
    an orphan that would have been closed stays OPEN."""

    class _Broken(_Alpaca):
        async def list_orders(self, *, status="all", limit=200):
            raise RuntimeError("alpaca 500")

    trades, tid = await _open_trade(db, order_id="err-1", symbol="AAPL")
    out = await Reconciler(alpaca=_Broken(), trades=trades).run_once()
    assert out == {"inserted": 0, "entry_fills": 0, "exits_closed": 0, "external_closed": 0, "canceled": 0, "errors": 1}
    t = await trades.get(tid)
    assert t.status == "OPEN"   # nothing was touched


@pytest.mark.asyncio
async def test_positions_error_on_second_run_preserves_prior_work(db):
    """Run 1 succeeds (ingests an external fill; skips the open trade whose
    position is live). Run 2's list_positions raises → errors=1, no raise,
    and crucially the error is NOT treated as an empty book (which would
    orphan-close every open trade); run 1's insert stays committed."""

    class _FlakyPositions(_Alpaca):
        async def list_positions(self):
            self.position_calls += 1
            if self.position_calls >= 2:
                raise RuntimeError("alpaca timeout")
            return list(self.positions)

    trades, tid = await _open_trade(db, order_id="live-1", symbol="AAPL")
    alpaca = _FlakyPositions(
        orders=[_broker_fill("ext-3", symbol="NVDA")],
        positions=[SimpleNamespace(symbol="AAPL", qty=10)],
    )
    rec = Reconciler(alpaca=alpaca, trades=trades)

    first = await rec.run_once()
    assert first["inserted"] == 1
    assert first["errors"] == 0

    second = await rec.run_once()
    assert second == {"inserted": 0, "entry_fills": 0, "exits_closed": 0, "external_closed": 0, "canceled": 0, "errors": 1}

    # Prior work committed; open trade NOT orphan-closed by the error.
    assert len(await _rows_with_order_id(trades, "ext-3")) == 1
    t = await trades.get(tid)
    assert t.status == "OPEN"


# ───────────────────────── broadcaster contract ─────────────────────────


@pytest.mark.asyncio
async def test_mixed_pass_with_none_broadcaster_does_not_raise(db):
    """One pass that hits BOTH publish sites (a PENDING_FILL cancel and an
    ENTERED orphan close) with broadcaster=None must complete cleanly."""
    trades, tid_pending = await _open_trade(
        db, order_id="pnd-1", symbol="PND", entered=False
    )
    _, tid_closed = await _open_trade(db, order_id="aapl-1", symbol="AAPL")
    # Close fill for AAPL (sell side vs the BUY entry). filled_at=None keeps
    # Direction 1 from ingesting it; _resolve_exit_price still matches it.
    # P.80 — the pending trade's OWN order must show terminal-no-fill at the
    # broker for the cancel to fire (an order merely MISSING from the window
    # now leaves the row OPEN instead of erasing it).
    alpaca = _Alpaca(orders=[
        _broker_fill("pnd-1", symbol="PND", status="canceled", price=None,
                     filled_at=None),
        _ours(_broker_fill("close-1", symbol="AAPL", side="SELL",
                           price=104.0, qty=10, filled_at=None)),
    ])

    out = await Reconciler(alpaca=alpaca, trades=trades, broadcaster=None).run_once()
    assert out == {"inserted": 0, "entry_fills": 0, "exits_closed": 0, "external_closed": 1, "canceled": 1, "readopted": 0, "orphaned_account_changed": 0, "errors": 0}

    pend = await trades.get(tid_pending)
    assert pend.status == "CANCELED"
    assert pend.reason == "NEVER_FILLED"
    closed = await trades.get(tid_closed)
    assert closed.status == "CLOSED"
    assert closed.exit_price == pytest.approx(104.0)
    assert closed.pnl == pytest.approx(40.0)  # (104-100)*10


@pytest.mark.asyncio
async def test_broadcaster_receives_cancel_and_close_events(db):
    """Same mixed pass with a real broadcaster: both TRADES events publish
    with the ids/statuses the dashboard keys on (no existing test asserted
    the reconciler's broadcast payloads)."""
    trades, tid_pending = await _open_trade(
        db, order_id="pnd-2", symbol="PND", entered=False
    )
    _, tid_closed = await _open_trade(db, order_id="aapl-2", symbol="AAPL")
    alpaca = _Alpaca(orders=[
        # P.80 — evidence-based cancel: the pending order is terminal-no-fill.
        _broker_fill("pnd-2", symbol="PND", status="canceled", price=None,
                     filled_at=None),
        _ours(_broker_fill("close-2", symbol="AAPL", side="SELL",
                           price=104.0, qty=10, filled_at=None)),
    ])
    bc = _Recorder()

    out = await Reconciler(alpaca=alpaca, trades=trades, broadcaster=bc).run_once()
    assert out["canceled"] == 1 and out["external_closed"] == 1

    assert all(topic == "TRADES" for topic, _ in bc.published)
    payloads = [p for _, p in bc.published]
    canceled = [p for p in payloads if p["status"] == "CANCELED"]
    closed = [p for p in payloads if p["status"] == "CLOSED"]
    assert len(canceled) == 1 and len(closed) == 1
    assert canceled[0]["id"] == tid_pending
    assert canceled[0]["reason"] == "NEVER_FILLED"
    assert closed[0]["id"] == tid_closed
    assert closed[0]["reason"] == "RECONCILED_EXTERNAL"
    assert closed[0]["exit_price"] == pytest.approx(104.0)
    assert closed[0]["pnl"] == pytest.approx(40.0)


# ───────────────────────── short-side sign ─────────────────────────


@pytest.mark.asyncio
async def test_short_entry_orphan_close_flips_pnl_sign(db):
    """A SELL entry orphan-closed at a LOWER price is a PROFIT (sign=-1
    branch), and the close leg is the OPPOSITE side: the BUY fill at 90 is
    used, not the decoy SELL fill. Existing tests only cover BUY entries."""
    trades, tid = await _open_trade(
        db, order_id="short-1", symbol="TSLA", side="SELL"
    )
    alpaca = _Alpaca(orders=[
        # Decoy: same symbol, same side as entry — NOT the close leg.
        _broker_fill("decoy-1", symbol="TSLA", side="SELL", price=999.0,
                     qty=10, filled_at=None),
        # The real close (buy-to-cover) at 90 — ours.
        _ours(_broker_fill("cover-1", symbol="TSLA", side="BUY", price=90.0,
                           qty=10, filled_at=None)),
    ])

    out = await Reconciler(alpaca=alpaca, trades=trades).run_once()
    assert out["external_closed"] == 1

    t = await trades.get(tid)
    assert t.status == "CLOSED"
    assert t.reason == "RECONCILED_EXTERNAL"
    assert t.exit_price == pytest.approx(90.0)
    assert t.pnl == pytest.approx(100.0)      # (90-100)*10*(-1)
    assert t.pnl_pct == pytest.approx(0.1)


# ───────────────────────── kill/pause decoupling ─────────────────────────


def test_reconciler_has_no_kill_or_pause_gate():
    """Canary: the reconciler is deliberately UNGATED by kill/pause state —
    it is read-repair, not trading, and must keep running when trading is
    halted (that is exactly when external closes pile up). If someone wires
    a kill switch into it, this fails and forces a conscious decision."""
    params = inspect.signature(Reconciler.__init__).parameters
    assert not any("kill" in name or "pause" in name for name in params)
    rec = Reconciler(alpaca=_Alpaca(), trades=None)
    assert not hasattr(rec, "kill_switch")
    assert not hasattr(rec, "paused")


# ───── P.91 Batch 4 review R6 — adopted own fills carry the RIGHT book ─────


@pytest.mark.parametrize(
    ("mode", "expected_source"),
    [("LIVE", "LIVE"), ("PAPER", "PAPER"), (None, "PAPER")],
)
@pytest.mark.asyncio
async def test_adopted_own_fill_is_tagged_with_the_running_mode(
    db, mode, expected_source
):
    """The own-fill adopt branch used to hardcode `source="PAPER"`.

    Since review C9 made `TradesRepo.list_open(source=...)` a strict equality
    filter, a LIVE position the reconciler recovered was written as a PAPER
    row and became PERMANENTLY invisible to both source-scoped LIVE gates —
    the concurrent-position cap (`paper.py` `_live_ceilings_block`) and the
    PDT day-trade count — while inflating the PAPER book. It is now tagged
    with the reconciler's own mode; an unknown mode falls back to the
    pre-review value so a row can never be written with a NULL source that
    every scoped read would drop."""
    trades = TradesRepo(db)
    order = _ours(_broker_fill("own-adopt-1", symbol="NVDA", qty=7))
    alp = _Alpaca(
        orders=[order],
        positions=[SimpleNamespace(symbol="NVDA", qty=7)],
    )
    rec = Reconciler(alpaca=alp, trades=trades, mode=mode)
    await rec.run_once()

    rows = await trades.list_open()
    adopted = [r for r in rows if r.alpaca_order_id == "own-adopt-1"]
    assert len(adopted) == 1, rows
    assert adopted[0].source == expected_source
    # and it is visible to the scoped read the LIVE cap actually uses
    scoped = await trades.list_open(source=expected_source)
    assert any(r.alpaca_order_id == "own-adopt-1" for r in scoped)


def test_reconciler_normalizes_mode_like_the_executor():
    """Mode strings must normalize the same way `PaperExecutor` does, or the
    two objects disagree about which book a position belongs to."""
    assert Reconciler(alpaca=_Alpaca(), trades=None, mode="live").mode == "LIVE"
    assert Reconciler(alpaca=_Alpaca(), trades=None, mode="").mode is None
    assert Reconciler(alpaca=_Alpaca(), trades=None).mode is None
