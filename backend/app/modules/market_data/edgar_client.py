"""SEC EDGAR Atom-feed poller — primary moat data source for P.C.

Per pivot plan §P.C.S1. Reads
`https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=8-K&output=atom`
and the static `https://www.sec.gov/files/company_tickers.json` map.

SEC fair-access policy:

  - Identifying `User-Agent` header REQUIRED — SEC blocks default UAs.
  - 10 req/sec hard cap. We default to 8/sec to leave headroom.
  - 429 → exponential backoff (capped at 60s).

The poller produces `Filing` records (defined in `events.py`). The
`EventRouter` consumes the output and dedupes by `accession_number` so
repeated polls within the same minute don't re-emit.

Note on parsing: the Atom feed's per-entry shape is intentionally
parsed against captured fixture XML
(`tests/fixtures/edgar/sample_8k.xml`) — both unit tests and live
production share the same parser, so any schema drift surfaces in CI
before it reaches operators.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import structlog

from app.modules.market_data.events import Filing

log = structlog.get_logger("md.edgar")


ATOM_NS = "{http://www.w3.org/2005/Atom}"

DEFAULT_RSS_URL = (
    "https://www.sec.gov/cgi-bin/browse-edgar"
    "?action=getcurrent&type=8-K&output=atom"
)
COMPANY_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"


# Title pattern: "8-K - Apple Inc. (0000320193) (Filer)"
TITLE_RE = re.compile(
    r"^(?P<form>[A-Z0-9/\-]+)\s*-\s*(?P<name>.+?)\s*\((?P<cik>\d{1,10})\)"
)
# Summary item pattern: "Item 2.02: Results of Operations..."
ITEM_RE = re.compile(r"Item\s+(\d+\.\d+)\s*:", re.IGNORECASE)
# Accession-number id pattern.
ACC_RE = re.compile(
    r"accession-number=(?P<acc>\d{10}-\d{2}-\d{6})"
)


@dataclass(slots=True)
class _RateLimiter:
    """Token-bucket rate limiter with backoff support."""
    rate_per_sec: int
    _window: list[float] = field(default_factory=list)
    _backoff_until: float = 0.0
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def acquire(self) -> None:
        async with self._lock:
            now = time.monotonic()
            if now < self._backoff_until:
                await asyncio.sleep(self._backoff_until - now)
                now = time.monotonic()
            self._window = [t for t in self._window if now - t < 1.0]
            if len(self._window) >= self.rate_per_sec:
                # Wait until the oldest call falls out of the 1-second window.
                wait = 1.0 - (now - self._window[0])
                await asyncio.sleep(max(0.0, wait))
                now = time.monotonic()
                self._window = [t for t in self._window if now - t < 1.0]
            self._window.append(now)

    def back_off(self, seconds: float) -> None:
        self._backoff_until = max(self._backoff_until, time.monotonic() + seconds)


# P.101 review 20 (LOOPS19-10) — the app's shipped default EDGAR User-Agent
# (config.py `edgar_user_agent`); SEC refuses it, so a 403 while it is in use
# has a known cause. Pinned equal to the config default by a test.
_SHIPPED_PLACEHOLDER_UA = "TRA-Trading/1.0 (operator@local)"


class EdgarClient:
    """Async SEC EDGAR client.

    Construct once; share across pollers. `aclose()` releases the httpx
    pool; safe to call multiple times.
    """

    def __init__(
        self,
        *,
        user_agent: str,
        rss_url: str = DEFAULT_RSS_URL,
        company_tickers_url: str = COMPANY_TICKERS_URL,
        rate_limit_per_sec: int = 8,
        timeout_s: float = 8.0,
        cik_cache_path: Path | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not user_agent or "@" not in user_agent:
            raise ValueError(
                "EDGAR user_agent must be set and contain a contact email "
                "per SEC fair-access policy"
            )
        self.user_agent = user_agent
        self.rss_url = rss_url
        self.company_tickers_url = company_tickers_url
        self.cik_cache_path = cik_cache_path
        self._rate = _RateLimiter(rate_per_sec=rate_limit_per_sec)
        self._client = client or httpx.AsyncClient(
            timeout=timeout_s,
            headers={"User-Agent": user_agent},
        )
        self._cik_to_ticker: dict[str, str] | None = None
        self._last_poll_at: datetime | None = None
        # P.58 — streak of consecutive HTTP errors (esp. SEC 403) so we
        # back off + stop flooding the log instead of hammering ~144k
        # rejected requests/day.
        self._http_err_streak = 0
        # P.101 review 20 (LOOPS19-10) — what the last poll could not do
        # (None after a clean answer) and the back-off it started, so the
        # event router's heartbeat can say 'backing off: SEC answered 403'
        # instead of reading dead with no reason. poll_8k still returns []
        # on a failure (never raises).
        self.last_error: str | None = None
        self.last_backoff_s: float = 0.0

    # ─────────────────────── public API ───────────────────────

    async def poll_8k(self, since: datetime) -> list[Filing]:
        """Return 8-K filings filed at-or-after `since`. Idempotent.

        Caller (EventRouter) is responsible for `accession_number`-level
        dedupe across polls.
        """
        await self._rate.acquire()
        try:
            r = await self._client.get(self.rss_url)
        except Exception as e:
            log.warning("edgar.fetch_err", err=str(e))
            self.last_error = f"EDGAR fetch failed: {type(e).__name__}"
            self.last_backoff_s = 0.0
            return []
        if r.status_code == 429:
            log.warning("edgar.rate_limited")
            self._rate.back_off(seconds=30.0)
            self.last_error = "SEC rate-limited the 8-K feed (HTTP 429)"
            self.last_backoff_s = 30.0
            return []
        if r.status_code >= 400:
            # P.58 — a persistent 4xx (esp. SEC 403 from fair-access / a
            # rejected User-Agent) was logged + retried EVERY poll
            # (~144k/day → 5,830 WARNs in the operator log). Back off with
            # an escalating delay (cap 5 min) and log at WARN only on the
            # first occurrence of a streak; the rest go to DEBUG.
            self._http_err_streak += 1
            backoff = min(300.0, 30.0 * self._http_err_streak)
            self._rate.back_off(seconds=backoff)
            # P.101 review 20 (LOOPS19-10) — SEC answers 403 both to a
            # User-Agent it does not accept and to an IP over its request
            # rate; only the app's own shipped placeholder is certain.
            if r.status_code == 403 and (
                (self.user_agent or "").strip() == _SHIPPED_PLACEHOLDER_UA
            ):
                _why = (
                    "; SEC requires a User-Agent with a real contact email - "
                    "this app is sending its placeholder (set EDGAR_USER_AGENT)"
                )
            elif r.status_code == 403:
                _why = (
                    "; SEC answers 403 to a User-Agent it does not accept or to "
                    "an IP over its request-rate limit"
                )
            else:
                _why = ""
            self.last_error = (
                f"SEC answered HTTP {r.status_code} "
                f"({self._http_err_streak} in a row) - no 8-K filings are "
                f"being read" + _why
            )
            self.last_backoff_s = backoff
            if self._http_err_streak == 1:
                log.warning(
                    "edgar.http_err",
                    status=r.status_code,
                    note="backing off; repeats logged at debug",
                )
            else:
                log.debug(
                    "edgar.http_err",
                    status=r.status_code,
                    streak=self._http_err_streak,
                    backoff_s=backoff,
                )
            return []
        self._http_err_streak = 0
        self.last_error = None
        self.last_backoff_s = 0.0
        self._last_poll_at = datetime.now(UTC)
        return await self._parse_atom(r.text, since=since)

    async def cik_to_ticker(self, cik: str) -> str | None:
        """Return ticker for a zero-padded CIK, or None if unknown.

        Lazily populates the in-memory map from disk cache or HTTP.
        """
        if self._cik_to_ticker is None:
            self._cik_to_ticker = await self._load_cik_map()
        return self._cik_to_ticker.get(cik.lstrip("0").zfill(10))

    async def aclose(self) -> None:
        with contextlib.suppress(Exception):
            await self._client.aclose()

    async def health(self) -> dict[str, Any]:
        return {
            "status": "OK",
            "user_agent": self.user_agent,
            "last_poll_at": (
                self._last_poll_at.isoformat() if self._last_poll_at else None
            ),
            "cik_map_loaded": self._cik_to_ticker is not None,
            "cik_map_size": (
                len(self._cik_to_ticker) if self._cik_to_ticker else 0
            ),
        }

    # ─────────────────────── parsing ───────────────────────

    async def _parse_atom(
        self, body: str, *, since: datetime
    ) -> list[Filing]:
        """Parse the Atom feed into Filing records.

        Best-effort: malformed entries are logged + skipped, never
        raised — one bad entry must not poison the whole batch.
        """
        try:
            root = ET.fromstring(body)
        except ET.ParseError as e:
            log.warning("edgar.parse_err", err=str(e))
            return []

        out: list[Filing] = []
        for entry in root.findall(f"{ATOM_NS}entry"):
            f = await self._parse_entry(entry, since=since)
            if f is not None:
                out.append(f)
        return out

    async def _parse_entry(
        self, entry: ET.Element, *, since: datetime
    ) -> Filing | None:
        title = (entry.findtext(f"{ATOM_NS}title") or "").strip()
        title_match = TITLE_RE.match(title)
        if not title_match:
            return None
        form = title_match.group("form").upper()
        cik_raw = title_match.group("cik")
        cik = cik_raw.zfill(10)

        # Find link rel="alternate" type="text/html"
        href: str | None = None
        for link in entry.findall(f"{ATOM_NS}link"):
            rel = link.attrib.get("rel", "alternate")
            if rel == "alternate":
                href = link.attrib.get("href")
                break
        if not href:
            return None

        # Updated → filed_at (UTC)
        updated_raw = (entry.findtext(f"{ATOM_NS}updated") or "").strip()
        try:
            filed_at = datetime.fromisoformat(updated_raw).astimezone(UTC)
        except ValueError:
            return None
        if filed_at < since:
            return None

        # Summary → item codes
        summary_raw = (entry.findtext(f"{ATOM_NS}summary") or "")
        items = tuple(sorted(set(ITEM_RE.findall(summary_raw))))

        # Accession number from id field
        id_raw = (entry.findtext(f"{ATOM_NS}id") or "").strip()
        m = ACC_RE.search(id_raw)
        if not m:
            return None
        accession = m.group("acc")

        # Resolve ticker (best-effort).
        try:
            ticker = await self.cik_to_ticker(cik)
        except Exception:
            ticker = None

        return Filing(
            cik=cik,
            ticker=ticker,
            form=form,
            items=items,
            accession_number=accession,
            filed_at=filed_at,
            title=title,
            url=href,
            summary=summary_raw.strip() or None,
        )

    # ─────────────────────── CIK→ticker map ───────────────────────

    async def _load_cik_map(self) -> dict[str, str]:
        # Disk cache first.
        if self.cik_cache_path is not None and self.cik_cache_path.exists():
            try:
                raw = json.loads(self.cik_cache_path.read_text(encoding="utf-8"))
                return self._normalize_cik_map(raw)
            except Exception as e:
                log.warning("edgar.cik_cache_read_err", err=str(e))

        # Network fetch.
        await self._rate.acquire()
        try:
            r = await self._client.get(self.company_tickers_url)
            r.raise_for_status()
            raw = r.json()
        except Exception as e:
            log.warning("edgar.cik_map_fetch_err", err=str(e))
            return {}

        if self.cik_cache_path is not None:
            try:
                self.cik_cache_path.parent.mkdir(parents=True, exist_ok=True)
                self.cik_cache_path.write_text(
                    json.dumps(raw), encoding="utf-8"
                )
            except Exception as e:
                log.debug("edgar.cik_cache_write_err", err=str(e))

        return self._normalize_cik_map(raw)

    @staticmethod
    def _normalize_cik_map(raw: Any) -> dict[str, str]:
        """SEC's company_tickers.json is `{"0": {cik_str:..., ticker:...}, ...}`.
        Return a flat `{padded_cik: ticker}` map."""
        out: dict[str, str] = {}
        if not isinstance(raw, dict):
            return out
        for v in raw.values():
            if not isinstance(v, dict):
                continue
            cik_v = v.get("cik_str") or v.get("cik")
            t = v.get("ticker")
            if cik_v is None or not t:
                continue
            try:
                out[str(int(cik_v)).zfill(10)] = str(t).upper()
            except (TypeError, ValueError):
                continue
        return out
