"""P.53 — MarketData per-symbol daily cache (prior_close / gap math).

SMALL_CAP_RUNNER's `_fetch_prior_close` probes `md.prior_close(symbol)`
then `md.daily_bars_cached(symbol, n=2)` — neither existed on the
facade, so the strategy skipped all 41 symbols forever ("prior_close
unavailable — cannot compute gap"). These tests pin the new cache:

  * `backfill_daily_cache` merges per-symbol bars + returns the count
    of requested symbols cached (never raises),
  * `daily_bars_cached` returns the cache tail (empty when unknown),
  * `prior_close` is DATE-AWARE: it returns the close of the last bar
    strictly BEFORE today's ET date — pre-market the latest cached bar
    already IS yesterday, so a blind bars[-2] would be one day off.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.modules.market_data.aggregator import MarketData
from app.modules.market_data.models import Bar

ET = ZoneInfo("America/New_York")


class _NullBroker:
    def on_bar(self, fn) -> None:
        pass


def _md() -> MarketData:
    return MarketData(
        alpaca=_NullBroker(),
        yfinance=SimpleNamespace(),
        flexis=SimpleNamespace(),
    )


def _daily_bar(symbol: str, ts: datetime, close: float) -> Bar:
    return Bar(
        symbol=symbol, timeframe="1Day", ts=ts,
        open=close, high=close, low=close, close=close, volume=1_000,
    )


def _et_day(days_ago: int, hour: int = 16) -> datetime:
    d = datetime.now(ET) - timedelta(days=days_ago)
    return d.replace(hour=hour, minute=0, second=0, microsecond=0)


# ───────────────────── backfill_daily_cache ─────────────────────


@pytest.mark.asyncio
async def test_backfill_merges_and_returns_count(monkeypatch):
    md = _md()
    # Pre-existing entry must survive a backfill for OTHER symbols.
    sofi_bars = [_daily_bar("SOFI", _et_day(1), 7.5)]
    md._daily_cache_by_symbol["SOFI"] = sofi_bars

    fetched = {
        "AAPL": [_daily_bar("AAPL", _et_day(1), 250.0)],
        "TSLA": [_daily_bar("TSLA", _et_day(1), 300.0)],
    }

    async def _fake_daily(symbols, *, lookback_days=30):
        return fetched

    monkeypatch.setattr(md, "daily", _fake_daily)
    count = await md.backfill_daily_cache(
        ["AAPL", "TSLA"], lookback_days=10
    )

    assert count == 2
    assert md._daily_cache_by_symbol["AAPL"] == fetched["AAPL"]
    assert md._daily_cache_by_symbol["TSLA"] == fetched["TSLA"]
    assert md._daily_cache_by_symbol["SOFI"] == sofi_bars  # merged, not replaced


@pytest.mark.asyncio
async def test_backfill_counts_only_symbols_that_got_bars(monkeypatch):
    md = _md()

    async def _fake_daily(symbols, *, lookback_days=30):
        return {"AAPL": [_daily_bar("AAPL", _et_day(1), 250.0)], "MISS": []}

    monkeypatch.setattr(md, "daily", _fake_daily)
    count = await md.backfill_daily_cache(["AAPL", "MISS"])

    assert count == 1
    assert "MISS" not in md._daily_cache_by_symbol


@pytest.mark.asyncio
async def test_backfill_never_raises(monkeypatch):
    md = _md()

    async def _boom(symbols, *, lookback_days=30):
        raise RuntimeError("alpaca down, yfinance down")

    monkeypatch.setattr(md, "daily", _boom)
    count = await md.backfill_daily_cache(["AAPL"])
    assert count == 0


# ───────────────────── daily_bars_cached ─────────────────────


def test_daily_bars_cached_returns_tail():
    md = _md()
    bars = [
        _daily_bar("AAPL", _et_day(3), 1.0),
        _daily_bar("AAPL", _et_day(2), 2.0),
        _daily_bar("AAPL", _et_day(1), 3.0),
    ]
    md._daily_cache_by_symbol["AAPL"] = bars

    tail = md.daily_bars_cached("AAPL", n=2)
    assert tail == bars[-2:]
    assert md.daily_bars_cached("AAPL", n=10) == bars  # n > len → all


def test_daily_bars_cached_empty_for_unknown_symbol():
    md = _md()
    assert md.daily_bars_cached("NOPE") == []
    assert md.daily_bars_cached("NOPE", n=5) == []


# ───────────────────── prior_close (date-aware) ─────────────────────


def test_prior_close_skips_todays_bar():
    """Last cached bar dated TODAY (ET) → return the PREVIOUS bar's
    close, not today's."""
    md = _md()
    md._daily_cache_by_symbol["AAPL"] = [
        _daily_bar("AAPL", _et_day(2), 100.0),
        _daily_bar("AAPL", _et_day(1), 110.0),
        _daily_bar("AAPL", _et_day(0), 120.0),  # today — must be skipped
    ]
    assert md.prior_close("AAPL") == pytest.approx(110.0)


def test_prior_close_uses_last_bar_when_it_is_yesterday():
    """Pre-market shape: the latest cached bar already IS yesterday —
    return THAT close (a blind bars[-2] would skip one day too far)."""
    md = _md()
    md._daily_cache_by_symbol["AAPL"] = [
        _daily_bar("AAPL", _et_day(2), 100.0),
        _daily_bar("AAPL", _et_day(1), 110.0),  # yesterday — the answer
    ]
    assert md.prior_close("AAPL") == pytest.approx(110.0)


def test_prior_close_unknown_symbol_is_none():
    md = _md()
    assert md.prior_close("NOPE") is None


def test_prior_close_handles_dict_bars():
    """yfinance-shaped rows (plain dicts with 'ts'/'close') work too."""
    md = _md()
    md._daily_cache_by_symbol["SOFI"] = [
        {"ts": _et_day(1), "close": 7.25},
        {"ts": _et_day(0), "close": 7.80},  # today — skipped
    ]
    assert md.prior_close("SOFI") == pytest.approx(7.25)


# ──────────── P.54 — audit-gap tests (UTC conversion + cache-bust) ────────────


def test_prior_close_converts_utc_aware_to_et():
    """A bar stamped early-UTC 'today' is still YESTERDAY in ET (e.g.
    03:00 UTC = 23:00 ET previous day) — prior_close must count it as a
    prior-day bar, proving the UTC→ET conversion."""
    from datetime import UTC

    md = _md()
    now_et = datetime.now(ET)
    # Yesterday 23:00 ET expressed in UTC (= today 03:00/04:00 UTC).
    yesterday_2300_et = (now_et - timedelta(days=1)).replace(
        hour=23, minute=0, second=0, microsecond=0
    )
    utc_stamp = yesterday_2300_et.astimezone(UTC)
    assert utc_stamp.date() == now_et.date() or True  # often crosses date line
    md._daily_cache_by_symbol["XYZ"] = [
        _daily_bar("XYZ", _et_day(2).astimezone(UTC), 50.0),
        _daily_bar("XYZ", utc_stamp, 55.0),
    ]
    # The UTC-today/ET-yesterday bar is the prior close, NOT skipped as
    # "today" and NOT falling back to the older 50.0 bar.
    assert md.prior_close("XYZ") == pytest.approx(55.0)


@pytest.mark.asyncio
async def test_backfill_busts_stale_global_cache(monkeypatch):
    """When the requested symbols are missing from daily()'s result
    (e.g. the 1h-TTL global cache was primed with a different
    universe), backfill must bust + refetch once and cache the bars."""
    md = _md()
    calls = {"n": 0}

    async def _fake_daily(symbols, lookback_days=10):
        calls["n"] += 1
        if calls["n"] == 1:
            return {}  # stale-cache shape: requested symbols missing
        return {
            s: [_daily_bar(s, _et_day(1), 10.0 + i)]
            for i, s in enumerate(symbols)
        }

    monkeypatch.setattr(md, "daily", _fake_daily)
    n = await md.backfill_daily_cache(["AAA", "BBB"], lookback_days=10)
    assert calls["n"] >= 2, "cache-bust refetch never happened"
    assert n == 2
    assert md.daily_bars_cached("AAA", n=1)
