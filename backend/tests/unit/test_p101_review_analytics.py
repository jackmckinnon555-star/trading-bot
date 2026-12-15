"""P.101 adversarial review — analytics findings not covered next to their
original tests.

  * A5 — the analytics-only yfinance fallback fetches the full window once,
    so a short request can't starve a long one for an hour.
  * A7 — missed opportunities read the skips for the trades' own window and
    say when the scan cap bound.
  * A10 — a breakeven trade is neither a win nor a loss in the streaks.
  * A12 — EDGAR filings are labelled filings in the event feed.
"""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.modules.analytics import daily_bars as db
from app.modules.analytics import journal_review as jr


@pytest.fixture(autouse=True)
def _clean():
    db.reset_fallback_cache()
    yield
    db.reset_fallback_cache()


class _YF:
    _available = True

    def __init__(self):
        self.calls = []

    async def daily(self, symbols, lookback_days=10):
        self.calls.append(lookback_days)
        n = int(lookback_days / 1.5)
        start = date(2025, 1, 1)
        return {symbols[0]: [
            {"ts": (start + timedelta(days=i)).isoformat(), "open": 1, "high": 1, "low": 1, "close": 1 + i,
             "volume": 1}
            for i in range(n)
        ]}


@pytest.mark.asyncio
async def test_a_short_fallback_request_does_not_starve_a_long_one():
    yf = _YF()
    st = SimpleNamespace(market_data=None, yfinance=yf)
    short = await db.get_daily_bars(st, "ZZZ", 5)
    long_ = await db.get_daily_bars(st, "ZZZ", 260)
    assert len(short.bars) == 5
    assert len(long_.bars) == 260
    assert len(yf.calls) == 1                     # one full fetch, then the cache


def _t(i, pnl, *, day):
    ent = datetime(2026, 9, day, 14, 0, tzinfo=UTC)
    return SimpleNamespace(id=i, symbol="AAA", side="BUY", qty=10, entry_price=100.0, exit_price=100.0,
                           entry_time=ent, exit_time=ent + timedelta(hours=2), pnl=pnl, reason="TARGET",
                           status="CLOSED", source="PAPER", signal_tags=["strat:RSI2_REVERSION"],
                           slippage_bps=None, exit_slippage_bps=None, note=None)


def test_breakeven_trades_are_not_a_losing_streak():
    out = jr.review_trades([_t(i, 0.0, day=1 + i) for i in range(4)] + [_t(9, 5.0, day=8)],
                           skipped_rows=[], mode="PAPER")
    streaks = next(f for f in out["findings"] if f["key"] == "streaks")
    assert streaks["longest_losing"] == 0
    assert streaks["breakeven"] == 4
    assert streaks["current"] == {"length": 1, "kind": "winning"}


@pytest.mark.asyncio
async def test_missed_opportunities_read_the_trades_window_and_report_the_cap(monkeypatch):
    seen = {}

    class _Audit:
        async def filter(self, *, actions=None, limit=100, since=None):
            seen.update(limit=limit, since=since)
            return []

    class _Trades:
        async def own_closed_trades_since(self, *, source, since=None):
            return [_t(1, 5.0, day=2), _t(2, -3.0, day=3)]

    async def _anchor(es, mode):
        return None, "all_time"

    monkeypatch.setattr("app.modules.analytics.account_equity.own_book_anchor", _anchor)
    st = SimpleNamespace(settings=SimpleNamespace(mode="PAPER"), trades_repo=_Trades(), audit_repo=_Audit(),
                         engine_state_repo=None)
    out = await jr.build_journal_review(st, n=20)
    assert seen["since"] == datetime(2026, 9, 2, 14, 0, tzinfo=UTC)
    assert seen["limit"] == jr.SKIP_SCAN_LIMIT
    assert out["missed_opportunities"]["truncated"] is False


@pytest.mark.asyncio
async def test_edgar_filings_are_labelled_filings():
    from app.api.events import events_recent

    filing = SimpleNamespace(accession_number="0001", filed_at="2026-09-14T13:00:00+00:00", ticker="AAA",
                             title="8-K", url="https://sec.gov/x", kind=None)

    class _Router:
        def recent(self, limit):
            return [filing]

    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(event_router=_Router())))
    out = await events_recent(req)
    assert out["items"][0]["kind"] == "filing" and out["items"][0]["source"] == "edgar"
