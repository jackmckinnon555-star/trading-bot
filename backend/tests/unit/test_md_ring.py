"""Ring buffer + multi-timeframe aggregation tests.

Step 12 acceptance: 5m → 15m at minute boundaries; 5m → 1h at hour
boundaries. Out-of-order replay is dropped with a warning.
"""
from __future__ import annotations
from datetime import datetime, timezone

import pytest

from app.modules.market_data.models import Bar
from app.modules.market_data.ring import RingBufferStore, SymbolRing


def _bar(minute: int, *, symbol: str = "AAPL", close: float = 100.0, volume: float = 1000.0) -> Bar:
    return Bar(
        symbol=symbol,
        timeframe="5Min",
        ts=datetime(2026, 4, 26, 14, minute, 0, tzinfo=timezone.utc),
        open=close,
        high=close + 0.10,
        low=close - 0.10,
        close=close,
        volume=volume,
        vwap=close,
    )


def test_ring_caps_5m_at_capacity():
    # P.55 — cap raised 250 → 700 (~9 RTH days) so compute_rvol's
    # min_days=5 baseline is satisfiable; assert against the constant
    # so the capacity contract (bounded ring) stays pinned.
    from app.modules.market_data.ring import CAP_5M

    ring = SymbolRing(symbol="AAPL")
    for i in range(CAP_5M + 50):
        b = Bar(
            symbol="AAPL",
            timeframe="5Min",
            ts=datetime(2026, 4, 26, 9, 0, 0, tzinfo=timezone.utc).replace(
                hour=9 + (i // 60) % 24, minute=(i * 5) % 60
            ),
            open=100, high=101, low=99, close=100, volume=1, vwap=100,
        )
        # Avoid timestamp collisions: shift by i seconds. Bar uses
        # @dataclass(slots=True) so we use replace() instead of __dict__.
        from dataclasses import replace
        b = replace(b, ts=b.ts.replace(second=i % 60))
        ring.bars_5m.append(b)
    assert len(ring.bars_5m) == CAP_5M


def test_5m_to_15m_aggregation_at_minute_boundary():
    ring = SymbolRing(symbol="AAPL")
    # Bars at minutes 0, 5, 10 should produce ONE 15m bar at boundary.
    for m in [0, 5, 10]:
        ring.push_5m(_bar(m, close=100.0 + m / 10.0))
    assert len(ring.bars_15m) == 1
    fifteen = ring.bars_15m[0]
    assert fifteen.timeframe == "15Min"
    # Bucket open is from the 0-minute bar's open
    assert fifteen.open == pytest.approx(100.0)
    # Close is from the 10-minute bar.
    assert fifteen.close == pytest.approx(101.0)
    # Volume is sum.
    assert fifteen.volume == pytest.approx(3000.0)


def test_5m_to_15m_starts_new_bucket_after_boundary():
    ring = SymbolRing(symbol="AAPL")
    for m in [0, 5, 10, 15, 20]:
        ring.push_5m(_bar(m))
    # Minutes 0/5/10 produced one 15m bar; 15/20 are still building (no
    # boundary yet — boundary at minute 25).
    assert len(ring.bars_15m) == 1


def test_5m_to_1h_aggregation_at_hour_boundary():
    ring = SymbolRing(symbol="AAPL")
    # Push bars from minute 0 through 55 — that's 12 bars.
    for m in range(0, 60, 5):
        ring.push_5m(_bar(m, close=100.0 + m * 0.01, volume=500))
    assert len(ring.bars_1h) == 1
    h = ring.bars_1h[0]
    assert h.timeframe == "1H"
    assert h.volume == pytest.approx(500 * 12)
    # Open is first bar's open; close is last bar's close.
    assert h.open == pytest.approx(100.0)
    assert h.close == pytest.approx(100.0 + 55 * 0.01)


def test_out_of_order_5m_is_rejected():
    ring = SymbolRing(symbol="AAPL")
    ring.push_5m(_bar(15))
    ring.push_5m(_bar(10))  # older — should be ignored
    closes = ring.closes("5Min")
    assert len(closes) == 1


def test_late_bar_warning_is_rate_limited(monkeypatch):
    """P.45.G2 — the ~15-min-delayed DEMO yfinance feed makes every bar
    'late'; the warning must fire at most once per symbol per window so
    a full trading day doesn't flood the log with tens of thousands of
    identical lines."""
    import app.modules.market_data.ring as ringmod

    warns: list[str] = []
    real_warning = ringmod.log.warning

    def _spy(event, *a, **k):
        if event == "ring.late_5m_bar":
            warns.append(event)
        return real_warning(event, *a, **k)

    monkeypatch.setattr(ringmod.log, "warning", _spy)

    ring = SymbolRing(symbol="AAPL")
    # 12 bars, all months-old (so every one is 'late'), strictly
    # increasing ts (so none is rejected as out-of-order).
    for m in range(0, 60, 5):
        ring.push_5m(_bar(m))

    # All 12 bars landed; only the first tripped a (rate-limited) warn.
    assert len(ring.closes("5Min")) == 12
    assert len(warns) == 1


def test_same_timestamp_replaces_previous():
    ring = SymbolRing(symbol="AAPL")
    ring.push_5m(_bar(15, close=100.0))
    ring.push_5m(_bar(15, close=100.5))
    closes = ring.closes("5Min")
    assert len(closes) == 1
    assert closes[0] == pytest.approx(100.5)


def test_store_dispatches_per_symbol():
    store = RingBufferStore()
    store.push_5m(_bar(0, symbol="AAPL"))
    store.push_5m(_bar(0, symbol="MSFT"))
    assert "AAPL" in store.symbols()
    assert "MSFT" in store.symbols()
    assert len(store.get("AAPL").closes("5Min")) == 1
    assert len(store.get("MSFT").closes("5Min")) == 1
