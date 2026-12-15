"""DemoBroker unit tests.

Pivot plan §P.13.1 T1.0.6 acceptance:
> submit → virtual fill at target hits; submit → virtual fill at stop;
> max-hold expiry; cancel + close API parity with AlpacaClient; account
> snapshot shape.
"""
from __future__ import annotations
from datetime import datetime, timedelta, timezone

import pytest

from app.modules.market_data.demo_broker import DemoBroker
from app.modules.market_data.models import Account, Bar, BracketRequest, Fill


# ───────────────────────── helpers ─────────────────────────


def _bracket(
    symbol: str = "AAPL",
    side: str = "BUY",
    qty: int = 100,
    entry: float = 100.0,
    target: float = 102.0,
    stop: float = 99.0,
) -> BracketRequest:
    return BracketRequest(
        symbol=symbol,
        side=side,
        qty=qty,
        entry_type="market",
        limit_price=None,
        take_profit_price=target,
        stop_price=stop,
        stop_limit_price=None,
        tif="day",
        client_order_id=f"test-{symbol}-{side}",
    )


def _bar(symbol: str, *, high: float, low: float, close: float,
         ts_offset_s: int = 0) -> Bar:
    # Use a fixed midday ET timestamp — avoid 15:55 ET EOD force-flat
    # tripping the test when wall-clock happens to be past close.
    base_ts = datetime(2026, 4, 28, 16, 0, tzinfo=timezone.utc)  # 12:00 ET
    return Bar(
        symbol=symbol,
        timeframe="5Min",
        ts=base_ts + timedelta(seconds=ts_offset_s),
        open=close,
        high=high,
        low=low,
        close=close,
        volume=10_000,
    )


# ───────────────────────── account shape ─────────────────────────


@pytest.mark.asyncio
async def test_account_starts_at_demo_equity():
    db = DemoBroker(starting_equity=50_000.0, slippage_bps=0.0)
    account = await db.get_account()
    assert isinstance(account, Account)
    assert account.equity == 50_000.0
    assert account.cash == 50_000.0
    assert account.trading_blocked is False
    assert account.pattern_day_trader is False


# ───────────────────────── submit + virtual fills ─────────────────────────


@pytest.mark.asyncio
async def test_submit_emits_entry_fill_callback():
    """The same `on_fill` hook AlpacaClient uses must fire on submit so
    PaperExecutor records the entry."""
    db = DemoBroker(slippage_bps=0.0)
    fills: list[Fill] = []
    db.on_fill(lambda f: _capture(fills, f))
    db._last_price["AAPL"] = 100.0  # avoid the bootstrap-midpoint path

    ref = await db.submit_bracket(_bracket(entry=100.0))
    assert ref.status == "filled"
    assert ref.qty == 100
    assert len(fills) == 1
    assert fills[0].leg == "entry"
    assert fills[0].symbol == "AAPL"
    assert fills[0].price == pytest.approx(100.0, abs=0.01)


@pytest.mark.asyncio
async def test_submit_buy_fill_at_target_hits():
    db = DemoBroker(slippage_bps=0.0)
    fills: list[Fill] = []
    db.on_fill(lambda f: _capture(fills, f))
    db._last_price["AAPL"] = 100.0

    await db.submit_bracket(_bracket(entry=100.0, target=102.0, stop=99.0))
    assert len(fills) == 1  # entry only

    # Bar with high >= target → target hit
    bar = _bar("AAPL", high=102.5, low=100.5, close=101.5)
    order = next(iter(db._open.values()))
    await db._check_triggers(order, bar)

    assert len(fills) == 2
    exit_fill = fills[-1]
    assert exit_fill.leg == "take_profit"
    assert exit_fill.price == pytest.approx(102.0, abs=0.01)
    assert order.order_id not in db._open


@pytest.mark.asyncio
async def test_submit_buy_fill_at_stop_hits():
    db = DemoBroker(slippage_bps=0.0)
    fills: list[Fill] = []
    db.on_fill(lambda f: _capture(fills, f))
    db._last_price["AAPL"] = 100.0

    await db.submit_bracket(_bracket(entry=100.0, target=102.0, stop=99.0))
    bar = _bar("AAPL", high=100.5, low=98.5, close=99.0)
    order = next(iter(db._open.values()))
    await db._check_triggers(order, bar)

    assert len(fills) == 2
    exit_fill = fills[-1]
    assert exit_fill.leg == "stop_loss"
    assert exit_fill.price == pytest.approx(99.0, abs=0.01)


@pytest.mark.asyncio
async def test_stop_wins_when_both_in_range():
    """When both stop and target are inside the bar's high/low range, the
    conservative model fires the stop first (worst-case for the trader)."""
    db = DemoBroker(slippage_bps=0.0)
    fills: list[Fill] = []
    db.on_fill(lambda f: _capture(fills, f))
    db._last_price["AAPL"] = 100.0

    await db.submit_bracket(_bracket(entry=100.0, target=101.0, stop=99.0))
    bar = _bar("AAPL", high=102.0, low=98.0, close=100.0)
    order = next(iter(db._open.values()))
    await db._check_triggers(order, bar)

    assert fills[-1].leg == "stop_loss"


@pytest.mark.asyncio
async def test_max_hold_expiry_closes_position():
    db = DemoBroker(slippage_bps=0.0)
    fills: list[Fill] = []
    db.on_fill(lambda f: _capture(fills, f))
    db._last_price["AAPL"] = 100.0

    await db.submit_bracket(_bracket(entry=100.0, target=102.0, stop=99.0))
    order = next(iter(db._open.values()))
    order.max_hold_seconds = 60
    # Pin entry_filled_at to the fixture base_ts so the elapsed-seconds
    # calc is deterministic against the bar's ts_offset_s.
    base_ts = datetime(2026, 4, 28, 16, 0, tzinfo=timezone.utc)
    order.entry_filled_at = base_ts
    # Bar 2 minutes later, no stop/target hit → max-hold should fire.
    bar = _bar("AAPL", high=100.5, low=99.5, close=100.0, ts_offset_s=120)
    await db._check_triggers(order, bar)

    assert order.order_id not in db._open
    assert any(f.leg is None for f in fills[1:])  # exit fill, no leg label


# ───────────────────────── cancel + close ─────────────────────────


@pytest.mark.asyncio
async def test_cancel_all_orders_returns_count_and_clears():
    db = DemoBroker(slippage_bps=0.0)
    db._last_price["AAPL"] = 100.0
    db._last_price["MSFT"] = 200.0
    await db.submit_bracket(_bracket(symbol="AAPL", entry=100.0, target=102.0, stop=99.0))
    await db.submit_bracket(_bracket(symbol="MSFT", entry=200.0, target=204.0, stop=198.0))

    n = await db.cancel_all_orders()
    assert n == 2
    assert db._open == {}


@pytest.mark.asyncio
async def test_close_all_positions_emits_exit_fills():
    db = DemoBroker(slippage_bps=0.0)
    fills: list[Fill] = []
    db.on_fill(lambda f: _capture(fills, f))
    db._last_price["AAPL"] = 101.0

    await db.submit_bracket(_bracket(entry=100.0, target=102.0, stop=99.0))
    out = await db.close_all_positions()
    assert len(out) == 1
    # Two fills: entry + close
    assert len(fills) == 2
    assert db._open == {}


# ───────────────────────── data methods ─────────────────────────


@pytest.mark.asyncio
async def test_get_quote_returns_synthetic_quote_when_last_price_known():
    db = DemoBroker()
    db._last_price["AAPL"] = 105.0
    quote = await db.get_quote("AAPL")
    assert quote is not None
    assert quote.symbol == "AAPL"
    assert quote.bid < 105.0 < quote.ask  # spread straddles last


@pytest.mark.asyncio
async def test_get_quote_returns_none_for_unknown_symbol():
    db = DemoBroker()
    assert await db.get_quote("ZZZZ") is None


@pytest.mark.asyncio
async def test_list_orders_returns_open_and_closed():
    db = DemoBroker(slippage_bps=0.0)
    db._last_price["AAPL"] = 100.0
    await db.submit_bracket(_bracket(entry=100.0, target=102.0, stop=99.0))
    # Close one and leave another open
    await db.submit_bracket(
        _bracket(symbol="MSFT", entry=200.0, target=204.0, stop=198.0)
    )
    db._last_price["MSFT"] = 200.0
    await db._close_order(
        next(o.order_id for o in db._open.values() if o.symbol == "AAPL"),
        reason="TARGET",
        price=102.0,
    )
    orders = await db.list_orders()
    assert len(orders) == 2
    statuses = {o.status for o in orders}
    assert "filled" in statuses


# ───────────────────────── parquet replay ─────────────────────────


def test_read_cache_returns_empty_when_no_files(tmp_path):
    db = DemoBroker(cache_root=tmp_path)
    bars = db._read_cache("AAPL", start=None, end=None)
    assert bars == []


@pytest.mark.asyncio
async def test_health_reports_demo_state():
    db = DemoBroker(starting_equity=42_000.0)
    h = await db.health()
    assert h["broker"] == "demo"
    assert h["starting_equity"] == 42_000.0
    assert h["open_orders"] == 0


# ───────────────────────── helpers ─────────────────────────


def _capture(target: list, item):
    """Sync helper that returns an awaitable so DemoBroker's `await fn(fill)`
    contract is honored."""
    target.append(item)

    async def _noop():
        return None

    return _noop()
