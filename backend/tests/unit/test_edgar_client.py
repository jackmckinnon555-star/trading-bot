"""EdgarClient — RSS parsing + CIK→ticker map + rate limiter.

Per pivot plan §P.C.S1. Uses captured fixture XML so tests run offline.
"""
from __future__ import annotations
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.modules.market_data.edgar_client import EdgarClient, _RateLimiter
from app.modules.market_data.events import Filing


FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "edgar"
SAMPLE_XML = FIXTURE_DIR / "sample_8k.xml"
CIK_MAP_FIXTURE = FIXTURE_DIR / "company_tickers.json"


def _client_with_fake_http(
    body_text: str = "",
    status_code: int = 200,
    cik_body: dict[str, Any] | None = None,
    cik_status: int = 200,
) -> EdgarClient:
    """Build an EdgarClient with a fake httpx client that returns the
    given fixture body for the RSS endpoint and the CIK map for the
    company-tickers URL."""
    fake_client = MagicMock()

    async def _get(url: str, **kw):
        resp = MagicMock()
        if "company_tickers" in url:
            resp.status_code = cik_status
            resp.json.return_value = cik_body or {}
            resp.raise_for_status = MagicMock()
            if cik_status >= 400:
                resp.raise_for_status = MagicMock(side_effect=Exception("err"))
        else:
            resp.status_code = status_code
            resp.text = body_text
        return resp

    fake_client.get = AsyncMock(side_effect=_get)
    fake_client.aclose = AsyncMock()

    return EdgarClient(
        user_agent="TRA Trading test@example.com",
        client=fake_client,
    )


# ─────────────────────────── construction ───────────────────────────


def test_constructor_requires_email_in_user_agent():
    with pytest.raises(ValueError):
        EdgarClient(user_agent="")
    with pytest.raises(ValueError):
        EdgarClient(user_agent="just a UA no contact info")


def test_constructor_accepts_valid_user_agent():
    c = EdgarClient(user_agent="App tester@example.com")
    assert c.user_agent == "App tester@example.com"


# ─────────────────────────── parsing ───────────────────────────


@pytest.mark.asyncio
async def test_poll_8k_parses_fixture():
    body = SAMPLE_XML.read_text(encoding="utf-8")
    client = _client_with_fake_http(body_text=body)
    since = datetime(2026, 4, 1, tzinfo=timezone.utc)
    filings = await client.poll_8k(since=since)
    assert len(filings) == 3
    f0 = filings[0]
    assert isinstance(f0, Filing)
    assert f0.form == "8-K"
    assert f0.cik == "0001534701"
    assert f0.accession_number == "0001534701-26-000020"
    assert f0.items == ("2.02", "9.01")
    assert "Phillips 66" in f0.title
    assert f0.url.startswith("https://www.sec.gov/")


@pytest.mark.asyncio
async def test_poll_8k_filters_by_since():
    body = SAMPLE_XML.read_text(encoding="utf-8")
    client = _client_with_fake_http(body_text=body)
    # All fixture entries are filed 2026-04-29; since 2026-04-30 → empty.
    filings = await client.poll_8k(
        since=datetime(2026, 4, 30, tzinfo=timezone.utc)
    )
    assert filings == []


@pytest.mark.asyncio
async def test_poll_8k_extracts_multiple_items():
    """The Laser Photonics entry has 4 items in the summary."""
    body = SAMPLE_XML.read_text(encoding="utf-8")
    client = _client_with_fake_http(body_text=body)
    filings = await client.poll_8k(
        since=datetime(2026, 4, 1, tzinfo=timezone.utc)
    )
    laser = [f for f in filings if "Laser Photonics" in f.title][0]
    assert set(laser.items) == {"1.01", "3.02", "7.01", "9.01"}


@pytest.mark.asyncio
async def test_poll_8k_returns_empty_on_429():
    client = _client_with_fake_http(status_code=429)
    filings = await client.poll_8k(
        since=datetime(2026, 4, 1, tzinfo=timezone.utc)
    )
    assert filings == []


@pytest.mark.asyncio
async def test_poll_8k_returns_empty_on_malformed_xml():
    client = _client_with_fake_http(body_text="<not><valid")
    filings = await client.poll_8k(
        since=datetime(2026, 4, 1, tzinfo=timezone.utc)
    )
    assert filings == []


@pytest.mark.asyncio
async def test_parse_skips_entries_with_missing_fields():
    """Entries without a usable id (no accession-number) are skipped."""
    body = """<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom">
<entry>
<title>8-K - Test Co (0000123456) (Filer)</title>
<link rel="alternate" type="text/html" href="https://example/x"/>
<updated>2026-04-29T09:00:00-04:00</updated>
<summary type="html">Item 2.02: Test</summary>
<id>not-a-real-id</id>
</entry>
</feed>
"""
    client = _client_with_fake_http(body_text=body)
    filings = await client.poll_8k(
        since=datetime(2026, 4, 1, tzinfo=timezone.utc)
    )
    assert filings == []


# ─────────────────────────── CIK→ticker ───────────────────────────


@pytest.mark.asyncio
async def test_cik_to_ticker_uses_disk_cache(tmp_path: Path):
    cache = tmp_path / "cik_ticker.json"
    cache.write_text(CIK_MAP_FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")
    fake_client = MagicMock()
    fake_client.get = AsyncMock(side_effect=AssertionError("network not used"))
    fake_client.aclose = AsyncMock()

    c = EdgarClient(
        user_agent="App test@example.com",
        cik_cache_path=cache,
        client=fake_client,
    )
    ticker = await c.cik_to_ticker("0000320193")
    assert ticker == "AAPL"


@pytest.mark.asyncio
async def test_cik_to_ticker_handles_unknown():
    c = _client_with_fake_http(
        cik_body=json.loads(CIK_MAP_FIXTURE.read_text(encoding="utf-8"))
    )
    assert await c.cik_to_ticker("9999999999") is None


@pytest.mark.asyncio
async def test_cik_to_ticker_pads_short_input():
    """Caller passes a non-padded CIK; map lookup still succeeds."""
    c = _client_with_fake_http(
        cik_body=json.loads(CIK_MAP_FIXTURE.read_text(encoding="utf-8"))
    )
    assert await c.cik_to_ticker("320193") == "AAPL"


@pytest.mark.asyncio
async def test_filings_carry_resolved_ticker():
    body = SAMPLE_XML.read_text(encoding="utf-8")
    client = _client_with_fake_http(
        body_text=body,
        cik_body=json.loads(CIK_MAP_FIXTURE.read_text(encoding="utf-8")),
    )
    filings = await client.poll_8k(
        since=datetime(2026, 4, 1, tzinfo=timezone.utc)
    )
    by_cik = {f.cik: f for f in filings}
    assert by_cik["0001534701"].ticker == "PSX"
    assert by_cik["0001830072"].ticker == "IPW"


# ─────────────────────────── rate limiter ───────────────────────────


@pytest.mark.asyncio
async def test_rate_limiter_allows_burst_up_to_cap():
    rl = _RateLimiter(rate_per_sec=4)
    start = time.monotonic()
    for _ in range(4):
        await rl.acquire()
    elapsed = time.monotonic() - start
    # Within the same second; should be near-instant.
    assert elapsed < 0.5


@pytest.mark.asyncio
async def test_rate_limiter_throttles_past_cap():
    rl = _RateLimiter(rate_per_sec=2)
    start = time.monotonic()
    for _ in range(4):
        await rl.acquire()
    elapsed = time.monotonic() - start
    # 3rd & 4th acquire have to wait for the 1-second window to roll over.
    assert elapsed >= 0.9


@pytest.mark.asyncio
async def test_rate_limiter_back_off_blocks():
    rl = _RateLimiter(rate_per_sec=10)
    rl.back_off(0.2)
    start = time.monotonic()
    await rl.acquire()
    assert time.monotonic() - start >= 0.2


# ─────────────────────────── health ───────────────────────────


@pytest.mark.asyncio
async def test_health_reports_user_agent_and_poll_state():
    body = SAMPLE_XML.read_text(encoding="utf-8")
    c = _client_with_fake_http(body_text=body)
    h = await c.health()
    assert h["status"] == "OK"
    assert "@" in h["user_agent"]
    assert h["last_poll_at"] is None  # never polled yet
    await c.poll_8k(since=datetime(2026, 4, 1, tzinfo=timezone.utc))
    h = await c.health()
    assert h["last_poll_at"] is not None
