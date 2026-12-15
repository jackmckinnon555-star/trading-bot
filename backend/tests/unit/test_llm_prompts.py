"""Prompt + user-message construction tests (P.C.S2)."""
from __future__ import annotations
from datetime import datetime, timezone

import pytest

from app.modules.market_data.events import Filing, NewsEvent
from app.modules.strategies.llm.prompts import (
    THESIS_V1,
    build_user_prompt,
    system_prompt,
    system_prompt_char_count,
)


# ─────────────────────────── system prompt ───────────────────────────


def test_system_prompt_meets_anthropic_cache_breakpoint():
    """Anthropic's 5-min ephemeral cache requires >= 1024 chars; we
    keep a comfortable margin so tweaks don't accidentally cross below."""
    assert system_prompt_char_count(THESIS_V1) >= 2000


def test_system_prompt_specifies_strict_json_only():
    p = system_prompt(THESIS_V1)
    assert "STRICT JSON ONLY" in p
    assert '"direction"' in p
    assert '"confidence"' in p
    assert '"thesis"' in p


def test_system_prompt_documents_all_directions():
    p = system_prompt(THESIS_V1)
    assert "BUY" in p and "SELL" in p and "PASS" in p


def test_system_prompt_unknown_version_raises():
    with pytest.raises(ValueError, match="unknown prompt version"):
        system_prompt("thesis_v999")


# ─────────────────────────── filing user prompt ───────────────────────────


def _filing(items: tuple[str, ...] = ("2.02", "9.01"), ticker: str | None = "AAPL") -> Filing:
    return Filing(
        cik="0000320193",
        ticker=ticker,
        form="8-K",
        items=items,
        accession_number="0000320193-26-000001",
        filed_at=datetime(2026, 4, 29, 13, 30, tzinfo=timezone.utc),
        title="8-K - Apple Inc. (0000320193) (Filer)",
        url="https://example/aapl-8k",
        summary="Item 2.02: Results of Operations",
    )


def test_filing_user_prompt_carries_canonical_fields():
    f = _filing()
    text = build_user_prompt(f)
    assert "EVENT_KIND: SEC 8-K filing" in text
    assert "TICKER: AAPL" in text
    assert "ITEMS: 2.02, 9.01" in text
    assert "ACCESSION_NUMBER: 0000320193-26-000001" in text
    assert "Apple Inc." in text


def test_filing_user_prompt_handles_missing_ticker():
    text = build_user_prompt(_filing(ticker=None))
    assert "TICKER: (unresolved)" in text


def test_filing_user_prompt_includes_ticker_context():
    text = build_user_prompt(
        _filing(),
        ticker_context={"last_close": 195.42, "atr14": 1.86, "regime": "BULL"},
    )
    assert "last_close: 195.42" in text
    assert "atr14: 1.86" in text
    assert "regime: BULL" in text


# ─────────────────────────── news user prompt ───────────────────────────


def _news() -> NewsEvent:
    return NewsEvent(
        symbol="AAPL",
        headline="Apple unveils new AI silicon at WWDC",
        summary="At WWDC keynote, Apple announces M5 Ultra with 64-core GPU.",
        url="https://example/wwdc",
        source="finnhub",
        published_at=datetime(2026, 6, 9, 14, 0, tzinfo=timezone.utc),
        event_id="finnhub-12345",
    )


def test_news_user_prompt_carries_headline_and_source():
    text = build_user_prompt(_news())
    assert "EVENT_KIND: News headline" in text
    assert "SYMBOL: AAPL" in text
    assert "SOURCE: finnhub" in text
    assert "Apple unveils new AI silicon at WWDC" in text


def test_news_user_prompt_handles_missing_summary():
    n = NewsEvent(
        symbol="AAPL",
        headline="brief",
        summary=None,
        url="https://example/x",
        source="finnhub",
        published_at=datetime(2026, 6, 9, 14, 0, tzinfo=timezone.utc),
        event_id="x",
    )
    text = build_user_prompt(n)
    assert "SUMMARY: (no summary)" in text


# ─────────────────────────── unsupported event ───────────────────────────


def test_unsupported_event_raises():
    with pytest.raises(ValueError, match="unsupported event kind"):
        build_user_prompt("not an event")  # type: ignore[arg-type]
