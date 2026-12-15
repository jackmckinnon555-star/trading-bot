"""P.98 adversarial review — pins for the confirmed findings.

C0 (HIGH) — the reconciler's broker-order read was bounded to 7 days
    ("comfortably past the 5-trading-day platform hold cap") while P.98 C
    raised that cap to 35 days for MULTI_DAY plans. From day 8 of a 21-day
    QUALITY hold the parent order and its bracket legs fell out of the read:
    a real stop fill was booked from a quote mid as RECONCILED_EXTERNAL, and
    the exit slippage P.98 B2 measures stayed NULL. The window now spans the
    longest hold the platform can apply, an OPEN row whose own order is still
    missing is fetched individually (nested legs), external-fill INGEST keeps
    its 7-day scope, and the executor's boot-time order-index rehydrate gets
    the same per-order fallback.

C1 (HIGH) — the operator's persisted hold toggle was replayed at boot only
    inside the optional baseline-subsystem block, after orchestrator.start().
    With the validation book off (the default), a toggle turned OFF came
    back ON on every relaunch. It is now restored onto SETTINGS before any
    engine is built.

C2 (LOW) — PaperExecutor.market_data was never wired, so the documented
    "last ring close" close-slippage reference was dead; it is wired now,
    with a staleness bound so an old bar never scores a fill sent now.
"""
from __future__ import annotations

import ast
import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from app.db.repos.slippage_repo import SlippageRepo
from app.db.repos.trades_repo import TradesRepo
from app.modules.executor.paper import RING_CLOSE_MAX_AGE_S, PaperExecutor
from app.modules.executor.reconciler import Reconciler
from app.modules.risk.config import (
    MAX_HOLD_CAP_MULTI_DAY_SECONDS,
    risk_flags_onto_settings,
)
from app.modules.risk.sizing import OrderPlan

KEY = "honor_registered_holds_multi_day"
APP = Path(__file__).resolve().parents[2] / "app"


# ─────────────────────────── C1 — boot restore ───────────────────────────


def test_risk_flags_onto_settings_applies_the_persisted_choice():
    s = SimpleNamespace(**{KEY: True})
    assert risk_flags_onto_settings(s, {KEY: False}) is True
    assert getattr(s, KEY) is False
    assert risk_flags_onto_settings(s, {KEY: True}) is True
    assert getattr(s, KEY) is True


@pytest.mark.parametrize("stored", [None, {}, [], "garbage", {"other": 1}])
def test_risk_flags_onto_settings_leaves_the_default_without_a_choice(stored):
    s = SimpleNamespace(**{KEY: True})
    assert risk_flags_onto_settings(s, stored) is False
    assert getattr(s, KEY) is True


def test_risk_flags_onto_settings_never_raises():
    assert risk_flags_onto_settings(None, {KEY: False}) is False

    class _Frozen:
        def __setattr__(self, k, v):
            raise AttributeError("frozen")

    assert risk_flags_onto_settings(_Frozen(), {KEY: False}) is False


def _lifespan_tree():
    src = (APP / "lifespan.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    parents: dict[ast.AST, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node
    return src, tree, parents


def _calls(tree, name):
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            fname = getattr(f, "id", None) or getattr(f, "attr", None)
            if fname == name:
                out.append(node)
    return out


def test_boot_restores_risk_flags_before_any_engine_is_built():
    """Structural pin (the verifier's own AST probe): the restore must run
    before `build_orchestrator(...)` — every engine is built from settings."""
    _src, tree, _parents = _lifespan_tree()
    restores = _calls(tree, "risk_flags_onto_settings")
    builds = _calls(tree, "build_orchestrator")
    assert restores, "lifespan no longer restores the persisted risk flags"
    assert builds
    assert min(r.lineno for r in restores) < min(b.lineno for b in builds)


def test_boot_restore_is_not_nested_in_the_optional_baseline_block():
    src, tree, parents = _lifespan_tree()
    restores = _calls(tree, "risk_flags_onto_settings")
    first = min(restores, key=lambda n: n.lineno)
    node = first
    while node in parents:
        node = parents[node]
        if isinstance(node, ast.If):
            test_src = ast.get_source_segment(src, node.test) or ""
            assert "_baseline_enabled_effective" not in test_src, (
                "the restore is gated on the optional validation-book subsystem"
            )


# ─────────────────────── C0 — reconciler order window ───────────────────────


def _plan(symbol="QUAL", side="BUY", qty=10):
    return OrderPlan(
        symbol=symbol, side=side, qty=qty, entry_price=100.0,
        stop_price=98.0, target_price=104.0, stop_limit_price=97.9,
        max_hold_seconds=21 * 86_400, price_tier="MID", atr_stop_mult=1.5,
        atr_target_mult=3.0, hold_mult=1.0, binding_cap="risk",
    )


class _SubmitAlpaca:
    def __init__(self, order_id):
        self._id = order_id

    async def submit_bracket(self, req):
        return SimpleNamespace(id=self._id, legs=[])

    async def get_account(self):
        return SimpleNamespace(equity=10_000_000.0)


async def _open_entered(db, order_id, symbol="QUAL"):
    trades = TradesRepo(db)
    ex = PaperExecutor(
        alpaca=_SubmitAlpaca(order_id), trades=trades,
        slippage=SlippageRepo(db), mode="PAPER",
    )
    res = await ex.submit(_plan(symbol), signal_score=0.7, signal_tags=["t"])
    assert res is not None
    await trades.update_fields(res.trade_id, sm_state="ENTERED")
    return trades, res.trade_id


def _parent_with_filled_stop(oid, *, symbol="QUAL", stop_fill=97.5, qty=10):
    """A 21-day-old bracket parent as AlpacaClient.get_order(nested=True)
    returns it: entry filled, stop leg filled, target leg canceled."""
    old = datetime.now(UTC) - timedelta(days=21)
    return SimpleNamespace(
        id=oid, symbol=symbol, side="BUY", qty=qty, status="filled",
        filled_avg_price=100.0, filled_qty=qty, filled_at=old,
        submitted_at=old, client_order_id="", order_type="market",
        legs=[
            SimpleNamespace(
                id=f"{oid}-tp", symbol=symbol, side="SELL", qty=qty,
                status="canceled", filled_avg_price=None, filled_qty=0,
                filled_at=None, order_type="limit",
            ),
            SimpleNamespace(
                id=f"{oid}-sl", symbol=symbol, side="SELL", qty=qty,
                status="filled", filled_avg_price=stop_fill, filled_qty=qty,
                filled_at=datetime.now(UTC) - timedelta(days=2),
                order_type="stop",
            ),
        ],
    )


class _WindowAlpaca:
    """The shared-account condition: the list read does NOT return our
    21-day-old parent (outside the window / pushed off the page)."""

    def __init__(self, *, orders=(), by_id=None, raise_on_get=False):
        self.orders = list(orders)
        self.by_id = dict(by_id or {})
        self.raise_on_get = raise_on_get
        self.after = "unset"
        self.get_calls: list[tuple[str, dict]] = []

    async def list_orders(self, *, status="all", limit=200, after=None):
        self.after = after
        return list(self.orders)

    async def list_positions(self):
        return []  # the stop closed the position

    async def get_quote(self, symbol):
        return SimpleNamespace(
            mid=99.0, two_sided=True, is_fresh=lambda *a, **k: True
        )

    async def get_order(self, order_id, *, nested=False):
        self.get_calls.append((order_id, {"nested": nested}))
        if self.raise_on_get:
            raise RuntimeError("broker down")
        return self.by_id.get(order_id)


class _NoGetOrderAlpaca(_WindowAlpaca):
    get_order = None  # a broker that cannot fetch a single order


@pytest.mark.asyncio
async def test_order_window_spans_the_longest_hold_the_platform_applies(db):
    alpaca = _WindowAlpaca()
    await Reconciler(alpaca=alpaca, trades=TradesRepo(db)).run_once()
    assert isinstance(alpaca.after, datetime)
    reach = datetime.now(UTC) - alpaca.after
    assert reach >= timedelta(seconds=MAX_HOLD_CAP_MULTI_DAY_SECONDS)


@pytest.mark.asyncio
async def test_a_stop_fill_on_day_19_of_a_21_day_hold_is_booked_as_a_STOP(db):
    """The finding's scenario end to end: the parent is not in the list
    read, so without the per-order fetch the row is closed from a quote mid
    as RECONCILED_EXTERNAL. With it, the real leg fill is booked."""
    trades, tid = await _open_entered(db, "ord-quality-21d")
    parent = _parent_with_filled_stop("ord-quality-21d", stop_fill=97.5)
    alpaca = _WindowAlpaca(orders=[], by_id={"ord-quality-21d": parent})

    await Reconciler(alpaca=alpaca, trades=trades).run_once()

    t = await trades.get(tid)
    assert t.status == "CLOSED"
    assert t.reason == "STOP"
    assert t.exit_price == pytest.approx(97.5)
    assert t.pnl == pytest.approx((97.5 - 100.0) * 10)
    assert alpaca.get_calls == [("ord-quality-21d", {"nested": True})]


@pytest.mark.asyncio
async def test_without_a_single_order_fetch_the_same_close_is_a_quote_guess(db):
    """Contrast pin: the mechanism the fix removes. A broker that cannot
    fetch one order falls back to a quote-mid RECONCILED_EXTERNAL close."""
    trades, tid = await _open_entered(db, "ord-no-fetch")
    alpaca = _NoGetOrderAlpaca(orders=[])

    await Reconciler(alpaca=alpaca, trades=trades).run_once()

    t = await trades.get(tid)
    assert t.status == "CLOSED"
    assert str(t.reason).startswith("RECONCILED_EXTERNAL")


@pytest.mark.asyncio
async def test_out_of_window_fetch_failure_never_raises(db):
    trades, tid = await _open_entered(db, "ord-broken")
    alpaca = _WindowAlpaca(orders=[], raise_on_get=True)
    out = await Reconciler(alpaca=alpaca, trades=trades).run_once()
    assert isinstance(out, dict)
    assert len(alpaca.get_calls) == 1  # stops at the first broker error


@pytest.mark.asyncio
async def test_orders_already_in_the_window_are_not_refetched(db):
    trades, _tid = await _open_entered(db, "ord-in-window")
    parent = _parent_with_filled_stop("ord-in-window")
    alpaca = _WindowAlpaca(orders=[parent], by_id={"ord-in-window": parent})
    await Reconciler(alpaca=alpaca, trades=trades).run_once()
    assert alpaca.get_calls == []


@pytest.mark.asyncio
async def test_external_fill_ingest_keeps_its_seven_day_scope(db):
    """Widening the read must not sweep a month of OTHER installs' shared-
    account fills into the trade log on the first pass after an upgrade."""
    now = datetime.now(UTC).replace(tzinfo=None)

    def _foreign(oid, submitted):
        return SimpleNamespace(
            id=oid, symbol="MSFT", side="BUY", status="filled",
            filled_avg_price=300.0, filled_at=submitted, submitted_at=submitted,
            qty=5, client_order_id="", legs=[],
        )

    alpaca = _WindowAlpaca(orders=[
        _foreign("foreign-old", now - timedelta(days=20)),
        _foreign("foreign-new", now - timedelta(days=2)),
    ])
    trades = TradesRepo(db)
    await Reconciler(alpaca=alpaca, trades=trades).run_once()
    ids = {t.alpaca_order_id for t in await trades.list_recent(limit=50)}
    assert "foreign-new" in ids
    assert "foreign-old" not in ids


class _RehydrateAlpaca(_SubmitAlpaca):
    def __init__(self, order_id, parent):
        super().__init__(order_id)
        self.parent = parent
        self.get_calls: list[tuple[str, bool]] = []

    async def list_orders(self, *, status="all", limit=200):
        return []  # the parent is past the newest-500 page

    async def get_order(self, order_id, *, nested=False):
        self.get_calls.append((order_id, nested))
        return self.parent if order_id == self.parent.id else None


@pytest.mark.asyncio
async def test_rehydrate_indexes_the_legs_of_an_out_of_page_parent(db):
    trades = TradesRepo(db)
    parent = _parent_with_filled_stop("ord-rh-35d")
    ex1 = PaperExecutor(
        alpaca=_RehydrateAlpaca("ord-rh-35d", parent), trades=trades,
        slippage=SlippageRepo(db), mode="PAPER",
    )
    res = await ex1.submit(_plan(), signal_score=0.7, signal_tags=[])
    assert res is not None

    alpaca2 = _RehydrateAlpaca("ord-rh-35d", parent)
    ex2 = PaperExecutor(
        alpaca=alpaca2, trades=trades, slippage=SlippageRepo(db), mode="PAPER",
    )
    assert await ex2.rehydrate_order_index() == 1
    assert ex2._order_index["ord-rh-35d-sl"] == res.trade_id
    assert ex2._order_index["ord-rh-35d-tp"] == res.trade_id
    assert alpaca2.get_calls == [("ord-rh-35d", True)]


def test_alpaca_get_order_nested_rolls_up_the_legs():
    import app.modules.market_data.alpaca_client as ac

    with patch.object(ac, "_ALPACA_AVAILABLE", True), \
         patch.object(ac, "TradingClient", MagicMock()), \
         patch.object(ac, "StockHistoricalDataClient", MagicMock()):
        c = ac.AlpacaClient(api_key="PKx", secret_key="s")

    captured: list[tuple] = []
    raw = SimpleNamespace(
        id="p1", client_order_id="", symbol="QUAL", side="buy", qty="10",
        status="filled", submitted_at=datetime.now(UTC), filled_at=None,
        filled_avg_price=None, filled_qty=None, legs=[], order_type="market",
    )

    def fake_get_order_by_id(*args):
        captured.append(args)
        return raw

    c._trading_client.get_order_by_id = fake_get_order_by_id
    asyncio.run(c.get_order("p1"))
    asyncio.run(c.get_order("p1", nested=True))
    assert captured[0] == ("p1",)  # the kill switch's call is unchanged
    assert len(captured[1]) == 2 and captured[1][1].nested is True


# ───────────────────── C2 — the ring-close reference ─────────────────────


def _ring(ts):
    bar = SimpleNamespace(close=102.0, ts=ts)
    return SimpleNamespace(last_bar=lambda symbol, **kw: bar)


def test_executor_accepts_market_data_and_uses_a_fresh_ring_close():
    ex = PaperExecutor(
        alpaca=SimpleNamespace(), trades=None, slippage=None,
        market_data=_ring(datetime.now(UTC)),
    )
    assert ex._last_ring_close("AAPL") == pytest.approx(102.0)


def test_a_stale_ring_bar_is_not_a_reference_for_a_close_sent_now():
    old = datetime.now(UTC) - timedelta(seconds=RING_CLOSE_MAX_AGE_S + 60)
    ex = PaperExecutor(
        alpaca=SimpleNamespace(), trades=None, slippage=None,
        market_data=_ring(old),
    )
    assert ex._last_ring_close("AAPL") is None


def test_every_executor_construction_site_wires_market_data():
    """Structural pin: lifespan + both soft_restart branches."""
    life = (APP / "lifespan.py").read_text(encoding="utf-8")
    settings = (APP / "api" / "settings.py").read_text(encoding="utf-8")
    assert "paper_executor.market_data = market_data" in life
    assert settings.count("market_data=market_data,") >= 2
