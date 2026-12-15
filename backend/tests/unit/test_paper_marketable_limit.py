"""P.70.B — spread-aware execution: marketable-limit entry + wide-spread skip.

A plain MARKET entry has unbounded slippage on a fast tick. P.70.B makes the
PaperExecutor send a marketable LIMIT entry in PAPER/LIVE (caps the fill price)
and SKIP an entry whose live spread has blown out — while leaving DEMO and the
quote-missing fallback on a plain market entry so a trade is never silently
blocked.

`_entry_order_type` is tested directly (unbound method + stub self); the
`submit` wiring is tested with a real PaperExecutor.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.db.repos.slippage_repo import SlippageRepo
from app.db.repos.trades_repo import TradesRepo
from app.modules.executor.paper import (
    MAX_ENTRY_SPREAD_BPS,
    PaperExecutor,
)
from app.modules.market_data.models import OrderRef, Quote
from app.modules.risk.sizing import OrderPlan


def _quote(bid: float, ask: float, *, fresh: bool = True) -> Quote:
    ts = datetime.now(UTC) if fresh else datetime.now(UTC) - timedelta(hours=2)
    return Quote(symbol="AAPL", ts=ts, bid=bid, ask=ask)


def _levels(stop: float, target: float) -> SimpleNamespace:
    return SimpleNamespace(stop=stop, target=target, stop_limit=stop)


def _stub_self(mode: str, quote: Quote | None, *, raise_on_quote: bool = False):
    async def _get_quote(symbol):
        if raise_on_quote:
            raise RuntimeError("quote feed down")
        return quote

    return SimpleNamespace(mode=mode, alpaca=SimpleNamespace(get_quote=_get_quote))


def _plan(side: str = "BUY") -> OrderPlan:
    stop, target, sl = (98.0, 104.0, 97.9) if side == "BUY" else (102.0, 96.0, 102.1)
    return OrderPlan(
        symbol="AAPL", side=side, qty=10, entry_price=100.0,
        stop_price=stop, target_price=target, stop_limit_price=sl,
        max_hold_seconds=3600, price_tier="MID", atr_stop_mult=1.5,
        atr_target_mult=3.0, hold_mult=1.0, binding_cap="risk",
    )


# ── _entry_order_type ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_demo_always_market():
    self = _stub_self("DEMO", _quote(99.99, 100.01))
    et, lim, skip = await PaperExecutor._entry_order_type(
        self, _plan("BUY"), _levels(98.0, 104.0)
    )
    assert (et, lim, skip) == ("market", None, None)


@pytest.mark.asyncio
async def test_paper_buy_marketable_limit_through_ask():
    self = _stub_self("PAPER", _quote(99.98, 100.02))
    et, lim, skip = await PaperExecutor._entry_order_type(
        self, _plan("BUY"), _levels(98.0, 104.0)
    )
    assert et == "limit"
    assert skip is None
    # Marketable: the limit sits THROUGH the ask (so it crosses + fills)...
    assert lim > 100.02
    # ...and stays a valid bracket base (stop < limit < target).
    assert 98.0 < lim < 104.0


@pytest.mark.asyncio
async def test_paper_sell_marketable_limit_through_bid():
    self = _stub_self("PAPER", _quote(99.98, 100.02))
    et, lim, skip = await PaperExecutor._entry_order_type(
        self, _plan("SELL"), _levels(102.0, 96.0)
    )
    assert et == "limit"
    assert lim < 99.98  # through the bid for a short entry
    assert 96.0 < lim < 102.0  # target < base < stop


@pytest.mark.asyncio
async def test_paper_wide_spread_skips():
    # 100.0 / 110.0 → ~952 bps spread, far past MAX_ENTRY_SPREAD_BPS.
    self = _stub_self("PAPER", _quote(100.0, 110.0))
    et, lim, skip = await PaperExecutor._entry_order_type(
        self, _plan("BUY"), _levels(98.0, 120.0)
    )
    assert skip is not None
    assert "wide_spread" in skip
    assert _quote(100.0, 110.0).spread_bps > MAX_ENTRY_SPREAD_BPS


@pytest.mark.asyncio
async def test_paper_no_quote_falls_back_to_market():
    self = _stub_self("PAPER", None)
    assert await PaperExecutor._entry_order_type(
        self, _plan("BUY"), _levels(98.0, 104.0)
    ) == ("market", None, None)


@pytest.mark.asyncio
async def test_paper_stale_quote_falls_back_to_market():
    self = _stub_self("PAPER", _quote(99.98, 100.02, fresh=False))
    assert await PaperExecutor._entry_order_type(
        self, _plan("BUY"), _levels(98.0, 104.0)
    ) == ("market", None, None)


@pytest.mark.asyncio
async def test_paper_quote_error_falls_back_to_market():
    self = _stub_self("PAPER", None, raise_on_quote=True)
    assert await PaperExecutor._entry_order_type(
        self, _plan("BUY"), _levels(98.0, 104.0)
    ) == ("market", None, None)


@pytest.mark.asyncio
async def test_marketable_limit_above_target_falls_back_to_market():
    """A stale plan vs a moved quote: the ask is already above the target, so a
    marketable limit there would invalidate the bracket → fall back to market
    rather than ship an Alpaca-rejecting order."""
    self = _stub_self("PAPER", _quote(103.9, 104.0))
    # target 104.0 — the through-ask limit would exceed it.
    et, lim, skip = await PaperExecutor._entry_order_type(
        self, _plan("BUY"), _levels(98.0, 104.0)
    )
    assert (et, lim, skip) == ("market", None, None)


# ── submit wiring (real PaperExecutor) ─────────────────────────────────────


class _CapturingAlpaca:
    def __init__(self, quote: Quote | None) -> None:
        self._quote = quote
        self.submitted: list = []

    async def get_quote(self, symbol):
        return self._quote

    # P.90 A3 — PAPER submits pass through the paper-ceilings gate,
    # which fail-safes (blocks) on a broken account read.
    async def get_account(self):
        return SimpleNamespace(equity=10_000_000.0)

    async def submit_bracket(self, req):
        self.submitted.append(req)
        now = datetime.now(UTC)
        return OrderRef(
            id="parent-1", client_order_id=req.client_order_id, symbol=req.symbol,
            side=req.side, qty=req.qty, status="new", submitted_at=now, legs=[],
        )


@pytest.mark.asyncio
async def test_submit_uses_marketable_limit_in_paper(db):
    alpaca = _CapturingAlpaca(_quote(99.98, 100.02))
    ex = PaperExecutor(
        alpaca=alpaca, trades=TradesRepo(db), slippage=SlippageRepo(db),
        mode="PAPER",
    )
    res = await ex.submit(_plan("BUY"), signal_score=0.7, signal_tags=["t"])
    assert res is not None
    assert len(alpaca.submitted) == 1
    req = alpaca.submitted[0]
    assert req.entry_type == "limit"
    assert req.limit_price is not None and req.limit_price > 100.02


@pytest.mark.asyncio
async def test_submit_skips_wide_spread_in_paper(db):
    alpaca = _CapturingAlpaca(_quote(100.0, 110.0))  # ~952 bps
    ex = PaperExecutor(
        alpaca=alpaca, trades=TradesRepo(db), slippage=SlippageRepo(db),
        mode="PAPER",
    )
    res = await ex.submit(_plan("BUY"), signal_score=0.7, signal_tags=["t"])
    assert res is None  # entry skipped
    assert alpaca.submitted == []  # no order ever reached the broker


@pytest.mark.asyncio
async def test_submit_demo_stays_market(db):
    alpaca = _CapturingAlpaca(_quote(99.98, 100.02))
    ex = PaperExecutor(
        alpaca=alpaca, trades=TradesRepo(db), slippage=SlippageRepo(db),
        mode="DEMO",
    )
    res = await ex.submit(_plan("BUY"), signal_score=0.7, signal_tags=["t"])
    assert res is not None
    req = alpaca.submitted[0]
    assert req.entry_type == "market"
    assert req.limit_price is None
