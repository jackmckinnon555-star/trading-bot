"""Typed event records emitted by the data ingestion layer.

Per pivot plan §P.C.S1. Two source kinds today:

  - `Filing`     — SEC EDGAR 8-K (also useful for 10-Q / 10-K later).
                   Source: `EdgarClient.poll_8k`.
  - `NewsEvent`  — company news headline.
                   Source: `FinnhubClient.get_company_news` (Polygon /
                   Anthropic-news in future).

Both are frozen + slot-d so the `EventRouter` can use them as dict keys
for dedupe without copying. The tagged-union `Event` is the type
strategies consume (`LlmEventStrategy` in P.C session 2).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Union

# ─────────────────────────── Filing ───────────────────────────


@dataclass(slots=True, frozen=True)
class Filing:
    """An SEC EDGAR filing (typically 8-K, occasionally 10-Q/K).

    `accession_number` is the canonical SEC unique id and is used by
    `EventRouter` for dedupe across polls.
    """
    cik: str                   # zero-padded 10 digits, e.g. "0000320193"
    ticker: str | None         # may be None when the CIK→ticker map misses
    form: str                  # "8-K", "10-Q", etc.
    items: tuple[str, ...]     # 8-K item codes, e.g. ("2.02", "9.01")
    accession_number: str      # SEC unique id; dedupe key
    filed_at: datetime         # UTC
    title: str                 # human-readable from RSS title field
    url: str                   # primary doc / filing index URL
    summary: str | None = None # RSS summary if present

    @property
    def kind(self) -> str:
        return "filing"


# ─────────────────────────── NewsEvent ───────────────────────────


@dataclass(slots=True, frozen=True)
class NewsEvent:
    """A company news headline from Finnhub / Polygon / equivalent.

    `event_id` + `symbol` together form the dedupe key — providers
    occasionally surface the same article under multiple tickers.
    """
    symbol: str
    headline: str
    summary: str | None
    url: str
    source: str                # "finnhub" | "polygon" | "yahoo" | ...
    published_at: datetime     # UTC
    event_id: str              # provider-side id

    @property
    def kind(self) -> str:
        return "news"


# ─────────────────────────── Tagged union ───────────────────────────


Event = Union[Filing, NewsEvent]


def event_dedupe_key(ev: Event) -> str:
    """Stable dedupe key — used by EventRouter's per-source LRU set.

    Different across (Filing, NewsEvent) so the same accession_number
    will never collide with a news event id by coincidence.
    """
    if isinstance(ev, Filing):
        return f"f:{ev.accession_number}"
    return f"n:{ev.source}:{ev.symbol}:{ev.event_id}"
