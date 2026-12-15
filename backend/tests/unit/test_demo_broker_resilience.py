"""P.45.A/E — DEMO real-data feed resilience over a full trading day.

These prove the Part A reliability work: the `data_source` grace
machine never flaps live↔simulated on a single transient failure,
`_next_bar` never freezes, and the yfinance fetch retries before
giving up. This is the safety net for a 6.5-hour DEMO session.
"""
from __future__ import annotations
from datetime import UTC, datetime

import pytest

from app.modules.market_data.demo_broker import DemoBroker
from app.modules.market_data.models import Bar
from app.modules.market_data.yfinance_client import YFinanceClient


def _bar(sym: str, close: float) -> Bar:
    return Bar(
        symbol=sym, timeframe="5Min", ts=datetime(2026, 5, 21, 14, 0, tzinfo=UTC),
        open=close, high=close * 1.001, low=close * 0.999,
        close=close, volume=10_000,
    )


def _live_broker() -> DemoBroker:
    """A DemoBroker primed into the 'live' state with one symbol."""
    broker = DemoBroker(yfinance=object())  # yfinance sentinel; we patch fetch
    broker._subscribed_bar_symbols.add("AAPL")
    broker._real_refresh_interval_s = 0.0  # no throttle in tests
    broker._replay_cache["AAPL"] = [_bar("AAPL", 250.0)]
    broker.data_source = "live"
    return broker


# ─────────────────── grace-period state machine ───────────────────


@pytest.mark.asyncio
async def test_transient_failure_degrades_not_simulated(monkeypatch):
    """One failed refresh must enter 'degraded' (grace window) — NOT
    flip straight to 'simulated'."""
    broker = _live_broker()

    async def _fail(_syms, **_kw):
        return {}

    monkeypatch.setattr(broker, "_fetch_real_bars", _fail)
    await broker._refresh_real_bars()
    assert broker.data_source == "degraded"


@pytest.mark.asyncio
async def test_sustained_outage_reaches_simulated(monkeypatch):
    """After the grace window elapses with continuous failures, the
    feed finally drops to 'simulated'."""
    broker = _live_broker()
    broker._grace_period_s = 0.0  # collapse the grace window for the test

    async def _fail(_syms, **_kw):
        return {}

    monkeypatch.setattr(broker, "_fetch_real_bars", _fail)
    await broker._refresh_real_bars()  # first failure sets _degraded_since
    await broker._refresh_real_bars()  # grace=0 -> simulated
    assert broker.data_source == "simulated"


@pytest.mark.asyncio
async def test_recovery_returns_to_live(monkeypatch):
    """A successful refresh after a failure clears the grace timer and
    returns the feed to 'live' — no permanent degradation."""
    broker = _live_broker()

    calls = {"n": 0}

    async def _flaky(_syms, **_kw):
        calls["n"] += 1
        if calls["n"] == 1:
            return {}  # first call fails
        return {"AAPL": [_bar("AAPL", 251.0)]}  # then recovers

    monkeypatch.setattr(broker, "_fetch_real_bars", _flaky)
    await broker._refresh_real_bars()
    assert broker.data_source == "degraded"
    await broker._refresh_real_bars()
    assert broker.data_source == "live"
    assert broker._degraded_since is None


# ─────────────────── stale guard / no freeze ───────────────────


def test_next_bar_serves_last_real_bar_while_degraded():
    """During 'degraded', `_next_bar` keeps serving the last real bar
    (bounded staleness) — it does not jump to synthetic noise."""
    broker = _live_broker()
    broker.data_source = "degraded"
    bar = broker._next_bar("AAPL")
    assert bar is not None
    assert bar.close == 250.0  # the real bar, not a synthetic walk


def test_next_bar_uses_synthetic_when_simulated():
    """Once fully 'simulated', `_next_bar` produces a synthetic bar —
    DEMO keeps moving, never freezes."""
    broker = _live_broker()
    broker.data_source = "simulated"
    broker._replay_cache["AAPL"] = []  # no real bars
    bar = broker._next_bar("AAPL")
    assert bar is not None
    assert bar.symbol == "AAPL"


# ─────────────────── yfinance retry / backoff ───────────────────


@pytest.mark.asyncio
async def test_download_retries_then_gives_up():
    """`_download_with_retry` retries a failing download and returns
    None after exhausting attempts — never raises."""
    client = YFinanceClient()
    client._available = True
    attempts = {"n": 0}

    class _AlwaysFails:
        @staticmethod
        def download(**_kwargs):
            attempts["n"] += 1
            raise RuntimeError("yahoo 429")

    client._yf = _AlwaysFails()  # type: ignore[assignment]
    # Shrink the backoff so the test is fast.
    import app.modules.market_data.yfinance_client as ycmod
    orig = ycmod._RETRY_BASE_DELAY_S
    ycmod._RETRY_BASE_DELAY_S = 0.001
    try:
        result = await client._download_with_retry(tickers=["AAPL"])
    finally:
        ycmod._RETRY_BASE_DELAY_S = orig
    assert result is None
    assert attempts["n"] >= 2  # retried, not one-and-done


@pytest.mark.asyncio
async def test_download_succeeds_on_retry():
    """A transient failure followed by success returns the result."""
    client = YFinanceClient()
    client._available = True
    attempts = {"n": 0}

    class _FlakyOnce:
        @staticmethod
        def download(**_kwargs):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise RuntimeError("transient")
            return "OK"

    client._yf = _FlakyOnce()  # type: ignore[assignment]
    import app.modules.market_data.yfinance_client as ycmod
    orig = ycmod._RETRY_BASE_DELAY_S
    ycmod._RETRY_BASE_DELAY_S = 0.001
    try:
        result = await client._download_with_retry(tickers=["AAPL"])
    finally:
        ycmod._RETRY_BASE_DELAY_S = orig
    assert result == "OK"
