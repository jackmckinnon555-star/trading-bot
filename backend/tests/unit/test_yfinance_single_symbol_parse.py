"""P.95 — a SINGLE-symbol yfinance fetch must not return NaN closes.

With ``group_by="ticker"`` yfinance returns MultiIndex columns
(``("SPY", "Close")``) even when exactly one ticker is requested. The
parser used the raw frame whenever ``len(sym_list) == 1``, so every
``row.get("Close")`` missed its key and produced ``nan``.

Blast radius was live, not theoretical: ``YFinanceClient.vix()`` fetches
``["^VIX"]`` alone and fed the regime classifier a NaN (every comparison
against NaN is False, so regime detection silently degraded), and
``/api/analytics`` fetches ``["SPY"]`` alone for its benchmark. Both were
returning NaN in production until this fix.
"""
from __future__ import annotations

import math

import pytest

pd = pytest.importorskip("pandas")

from app.modules.market_data.yfinance_client import (  # noqa: E402
    YFinanceClient,
    _frame_for_symbol,
)


def _multiindex_frame(symbols: list[str], n: int = 3):
    """A yfinance-shaped frame: MultiIndex (ticker, field) columns."""
    idx = pd.date_range("2026-01-02", periods=n, freq="D", tz="UTC")
    cols = pd.MultiIndex.from_product(
        [symbols, ["Open", "High", "Low", "Close", "Volume"]]
    )
    data = {}
    for s_i, sym in enumerate(symbols):
        base = 100.0 + 10 * s_i
        data[(sym, "Open")] = [base + i for i in range(n)]
        data[(sym, "High")] = [base + i + 1 for i in range(n)]
        data[(sym, "Low")] = [base + i - 1 for i in range(n)]
        data[(sym, "Close")] = [base + i + 0.5 for i in range(n)]
        data[(sym, "Volume")] = [1_000_000 + i for i in range(n)]
    return pd.DataFrame(data, index=idx, columns=cols)


def _flat_frame(n: int = 3):
    """An older yfinance shape: flat single-level columns."""
    idx = pd.date_range("2026-01-02", periods=n, freq="D", tz="UTC")
    return pd.DataFrame(
        {
            "Open": [100.0 + i for i in range(n)],
            "High": [101.0 + i for i in range(n)],
            "Low": [99.0 + i for i in range(n)],
            "Close": [100.5 + i for i in range(n)],
            "Volume": [1_000_000 + i for i in range(n)],
        },
        index=idx,
    )


# ───────────────────────── frame selection ─────────────────────────


def test_selects_the_ticker_subframe_for_a_single_symbol():
    """THE regression: one ticker, MultiIndex columns."""
    df = _multiindex_frame(["SPY"])
    sub = _frame_for_symbol(df, "SPY")
    assert list(sub.columns) == ["Open", "High", "Low", "Close", "Volume"]
    assert sub["Close"].iloc[0] == pytest.approx(100.5)


def test_selects_the_ticker_subframe_for_multiple_symbols():
    df = _multiindex_frame(["SPY", "QQQ"])
    assert _frame_for_symbol(df, "QQQ")["Close"].iloc[0] == pytest.approx(110.5)


def test_flat_frame_passes_through_unchanged():
    df = _flat_frame()
    assert _frame_for_symbol(df, "SPY") is df


def test_unknown_ticker_falls_back_to_the_whole_frame():
    df = _multiindex_frame(["SPY"])
    assert _frame_for_symbol(df, "NOPE") is df


# ───────────────────────── end-to-end parse ─────────────────────────


class _FakeYF:
    def __init__(self, df):
        self._df = df

    def download(self, **kwargs):
        return self._df


@pytest.mark.asyncio
async def test_daily_single_symbol_returns_finite_closes(monkeypatch):
    c = YFinanceClient()
    c._yf = _FakeYF(_multiindex_frame(["^VIX"]))
    c._available = True
    out = await c.daily(["^VIX"], lookback_days=5)
    rows = out["^VIX"]
    assert rows, "single-symbol fetch produced no rows"
    for r in rows:
        assert math.isfinite(r["close"]) and r["close"] > 0, (
            f"NaN/non-positive close leaked through: {r}"
        )


@pytest.mark.asyncio
async def test_vix_returns_a_real_number_not_nan(monkeypatch):
    """`vix()` fetches exactly one symbol — the live break."""
    c = YFinanceClient()
    c._yf = _FakeYF(_multiindex_frame(["^VIX"]))
    c._available = True
    v = await c.vix()
    assert v is not None and math.isfinite(v), "vix() returned NaN/None"


@pytest.mark.asyncio
async def test_non_finite_close_bars_are_dropped_not_emitted(monkeypatch):
    """A bar we cannot price must be dropped, never emitted as NaN."""
    df = _multiindex_frame(["SPY"], n=3)
    df[("SPY", "Close")] = [100.5, float("nan"), 102.5]
    c = YFinanceClient()
    c._yf = _FakeYF(df)
    c._available = True
    rows = (await c.daily(["SPY"], lookback_days=5))["SPY"]
    closes = [r["close"] for r in rows]
    assert all(math.isfinite(x) and x > 0 for x in closes)
    assert float("nan") not in closes
    assert len(rows) <= 3
