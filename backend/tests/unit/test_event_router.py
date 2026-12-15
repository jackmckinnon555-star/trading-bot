"""EventRouter — fan-in queue, dedupe, queue cap, source isolation.

Per pivot plan §P.C.S1.
"""
from __future__ import annotations
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.modules.market_data.event_router import EventRouter, _LruSet
from app.modules.market_data.events import Filing, NewsEvent


def _filing(acc: str, *, cik: str = "0000320193", ticker: str = "AAPL") -> Filing:
    return Filing(
        cik=cik,
        ticker=ticker,
        form="8-K",
        items=("2.02",),
        accession_number=acc,
        filed_at=datetime(2026, 4, 29, 13, 30, tzinfo=timezone.utc),
        title=f"8-K - Test ({cik})",
        url=f"https://example/{acc}",
        summary=None,
    )


def _news(event_id: str, *, symbol: str = "AAPL") -> NewsEvent:
    return NewsEvent(
        symbol=symbol,
        headline=f"news {event_id}",
        summary=None,
        url=f"https://example/news/{event_id}",
        source="finnhub",
        published_at=datetime(2026, 4, 29, 13, 0, tzinfo=timezone.utc),
        event_id=event_id,
    )


# ─────────────────────────── _LruSet ───────────────────────────


def test_lru_set_evicts_oldest():
    s = _LruSet(cap=3)
    s.add("a")
    s.add("b")
    s.add("c")
    s.add("d")
    assert "a" not in s
    assert {"b", "c", "d"}.issubset(set(s._items))


def test_lru_set_dedup_promotes_to_most_recent():
    s = _LruSet(cap=3)
    s.add("a")
    s.add("b")
    s.add("c")
    s.add("a")  # re-touch a → moves to end
    s.add("d")  # evicts b, not a
    assert "a" in s
    assert "b" not in s


# ─────────────────────────── enqueue + dedupe ───────────────────────────


@pytest.mark.asyncio
async def test_enqueue_dedupes_filings():
    er = EventRouter(edgar=MagicMock(), finnhub=None)
    f = _filing("ACC-1")
    assert await er._enqueue(f, source="edgar") is True
    assert await er._enqueue(f, source="edgar") is False
    assert er.queue_size() == 1


@pytest.mark.asyncio
async def test_enqueue_dedupes_news():
    er = EventRouter(edgar=None, finnhub=MagicMock(), watchlist=["AAPL"])
    n = _news("EV-1")
    assert await er._enqueue(n, source="finnhub_news") is True
    assert await er._enqueue(n, source="finnhub_news") is False


@pytest.mark.asyncio
async def test_enqueue_unknown_source_returns_false():
    er = EventRouter()
    f = _filing("ACC-X")
    assert await er._enqueue(f, source="bogus") is False


@pytest.mark.asyncio
async def test_dedupe_keys_are_typed_per_source():
    """Filings and news with the same numeric id must NOT collide because
    `event_dedupe_key` prefixes by kind."""
    er = EventRouter(edgar=MagicMock(), finnhub=MagicMock(), watchlist=["AAPL"])
    assert await er._enqueue(_filing("12345"), source="edgar") is True
    assert (
        await er._enqueue(_news("12345"), source="finnhub_news") is True
    )
    assert er.queue_size() == 2


# ─────────────────────────── queue cap ───────────────────────────


@pytest.mark.asyncio
async def test_queue_drops_oldest_when_full():
    er = EventRouter(edgar=MagicMock(), max_queue=3)
    for i in range(5):
        await er._enqueue(_filing(f"A-{i}"), source="edgar")
    # Queue caps at 3 — should hold the most recent 3 filings (A-2, A-3, A-4).
    assert er.queue_size() == 3
    drained = await er.drain_available()
    accs = {f.accession_number for f in drained if isinstance(f, Filing)}
    assert "A-0" not in accs
    assert "A-4" in accs


# ─────────────────────────── drain_available ───────────────────────────


@pytest.mark.asyncio
async def test_drain_available_pulls_pending_events():
    er = EventRouter(edgar=MagicMock())
    for i in range(3):
        await er._enqueue(_filing(f"D-{i}"), source="edgar")
    drained = await er.drain_available(max_items=10)
    assert len(drained) == 3


@pytest.mark.asyncio
async def test_drain_available_empty_returns_empty_list():
    er = EventRouter()
    assert await er.drain_available() == []


@pytest.mark.asyncio
async def test_drain_available_respects_max_items():
    er = EventRouter(edgar=MagicMock())
    for i in range(10):
        await er._enqueue(_filing(f"M-{i}"), source="edgar")
    drained = await er.drain_available(max_items=3)
    assert len(drained) == 3
    # Remaining 7 still in queue
    assert er.queue_size() == 7


# ─────────────────────────── source loops ───────────────────────────


@pytest.mark.asyncio
async def test_poll_edgar_calls_client_and_enqueues():
    edgar = MagicMock()
    edgar.poll_8k = AsyncMock(
        return_value=[_filing("L-1"), _filing("L-2")]
    )
    er = EventRouter(edgar=edgar, edgar_poll_seconds=0)
    await er._poll_edgar()
    drained = await er.drain_available()
    assert len(drained) == 2
    edgar.poll_8k.assert_called_once()


@pytest.mark.asyncio
async def test_poll_finnhub_news_skips_when_watchlist_empty():
    finnhub = MagicMock()
    finnhub.get_company_news = AsyncMock()
    er = EventRouter(finnhub=finnhub, watchlist=[])
    await er._poll_finnhub_news()
    finnhub.get_company_news.assert_not_called()


@pytest.mark.asyncio
async def test_poll_finnhub_news_pulls_per_symbol():
    finnhub = MagicMock()

    async def _per_sym(sym, *, since):
        return [_news(f"EV-{sym}", symbol=sym)]

    finnhub.get_company_news = AsyncMock(side_effect=_per_sym)
    er = EventRouter(
        finnhub=finnhub,
        watchlist=["AAPL", "MSFT"],
        news_poll_seconds=0,
    )
    await er._poll_finnhub_news()
    drained = await er.drain_available()
    syms = {n.symbol for n in drained if isinstance(n, NewsEvent)}
    assert syms == {"AAPL", "MSFT"}


# ─────────────────────────── lifecycle ───────────────────────────


@pytest.mark.asyncio
async def test_start_stop_is_idempotent():
    edgar = MagicMock()
    edgar.poll_8k = AsyncMock(return_value=[])
    er = EventRouter(edgar=edgar, edgar_poll_seconds=10)
    await er.start()
    assert er.started is True
    await er.start()  # no-op second call
    await er.stop()
    assert er.started is False


@pytest.mark.asyncio
async def test_start_skipped_when_no_sources():
    er = EventRouter(edgar=None, finnhub=None)
    await er.start()
    assert er.started is True
    assert er.queue_size() == 0
    await er.stop()


# ─────────────────────────── health ───────────────────────────


def test_health_lists_sources_and_metrics():
    edgar = MagicMock()
    finnhub = MagicMock()
    er = EventRouter(edgar=edgar, finnhub=finnhub, watchlist=["AAPL"])
    h = er.health()
    assert "edgar" in h["sources"]
    assert "finnhub_news" in h["sources"]
    assert h["sources"]["edgar"]["enabled"] is True
    assert h["queue_max"] == 1024
    assert h["watchlist"] == ["AAPL"]
