"""Finnhub client — news + earnings calendar.

Free tier limits (per plan §2.4): 60 calls/min. We rate-limit to 12/min in
the engine to leave headroom for ad-hoc UI queries.

Used by:
  - `news/` API endpoints + NEWS WS topic.
  - `risk/entry_gates.py` earnings-window check (24h before/after).
"""
from __future__ import annotations

import asyncio
import time
from datetime import UTC
from typing import Any

import httpx
import structlog

log = structlog.get_logger("md.finnhub")

BASE_URL = "https://finnhub.io/api/v1"
DEFAULT_TIMEOUT = 5.0


class FinnhubClient:
    def __init__(self, api_key: str | None, *, calls_per_minute: int = 12):
        self._api_key = api_key
        self._calls_per_minute = calls_per_minute
        self._call_window: list[float] = []
        self._lock = asyncio.Lock()
        self._client = httpx.AsyncClient(timeout=DEFAULT_TIMEOUT)
        self._enabled = bool(api_key)
        # P.101 review 20 (SD2) — what the last request could not do (None
        # after a clean answer). Never the exception text: httpx puts the
        # full URL, with `token=<api key>`, into it.
        self.last_error: str | None = None
        if not self._enabled:
            log.info("finnhub.disabled_no_key")

    @property
    def enabled(self) -> bool:
        """P.55 — True when an API key is configured. Lifespan always
        constructs a FinnhubClient (even keyless, where every `_get`
        silently returns None), so capability checks must use THIS —
        `ctx.finnhub is not None` is always true and routed
        EarningsShortVol away from its yfinance calendar fallback."""
        return self._enabled

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _budget(self) -> bool:
        async with self._lock:
            now = time.monotonic()
            self._call_window = [t for t in self._call_window if now - t < 60.0]
            if len(self._call_window) >= self._calls_per_minute:
                return False
            self._call_window.append(now)
            return True

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        if not self._enabled:
            return None
        if not await self._budget():
            log.warning("finnhub.rate_limited", path=path)
            self.last_error = "Finnhub call budget exhausted (this app's per-minute limit)"
            return None
        full = {"token": self._api_key, **(params or {})}
        try:
            r = await self._client.get(f"{BASE_URL}{path}", params=full)
            r.raise_for_status()
            out = r.json()
            self.last_error = None
            return out
        except httpx.HTTPStatusError as e:
            log.warning("finnhub.http_err", path=path, status=e.response.status_code)
            self.last_error = (
                f"Finnhub answered HTTP {e.response.status_code} for {path}"
            )
        except Exception as e:
            # P.101 review 20 — the type only: the text can carry the URL
            # (and so the api key).
            log.warning("finnhub.req_err", path=path, err=type(e).__name__)
            self.last_error = f"Finnhub request failed: {type(e).__name__}"
        return None

    async def company_news(
        self, symbol: str, *, days_back: int = 1
    ) -> list[dict[str, Any]]:
        from datetime import datetime, timedelta

        end = datetime.now(UTC).date()
        start = end - timedelta(days=days_back)
        data = await self._get(
            "/company-news",
            {"symbol": symbol, "from": start.isoformat(), "to": end.isoformat()},
        )
        return list(data) if isinstance(data, list) else []

    async def earnings_calendar(
        self, *, from_date: str, to_date: str, symbol: str | None = None
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"from": from_date, "to": to_date}
        if symbol:
            params["symbol"] = symbol
        data = await self._get("/calendar/earnings", params)
        if not isinstance(data, dict):
            return []
        return list(data.get("earningsCalendar", []) or [])

    async def quote(self, symbol: str) -> dict[str, Any] | None:
        data = await self._get("/quote", {"symbol": symbol})
        if not isinstance(data, dict):
            return None
        return data

    # ─────────────── P.C.S1 typed wrapper ───────────────

    async def get_company_news(
        self, symbol: str, *, since: datetime | None = None  # noqa: F821
    ) -> list[NewsEvent]:  # noqa: F821
        """Typed news events for `EventRouter` consumption.

        Returns `[]` when the API key is unset / rate-limited / errors.
        Each event carries a stable `event_id` (Finnhub's `id` field) so
        the router can dedupe across polls.
        """
        from datetime import datetime, timedelta

        from app.modules.market_data.events import NewsEvent

        if since is None:
            since = datetime.now(UTC) - timedelta(days=1)

        # Finnhub's `company-news` accepts a date range. Pull the day that
        # contains `since` plus today.
        end_date = datetime.now(UTC).date()
        start_date = since.date()
        data = await self._get(
            "/company-news",
            {
                "symbol": symbol,
                "from": start_date.isoformat(),
                "to": end_date.isoformat(),
            },
        )
        if not isinstance(data, list):
            return []

        out: list[NewsEvent] = []
        for raw in data:
            if not isinstance(raw, dict):
                continue
            ts_raw = raw.get("datetime")
            if not isinstance(ts_raw, (int, float)):
                continue
            published_at = datetime.fromtimestamp(int(ts_raw), tz=UTC)
            if published_at < since:
                continue
            event_id = str(raw.get("id") or raw.get("url") or "")
            if not event_id:
                continue
            out.append(
                NewsEvent(
                    symbol=symbol.upper(),
                    headline=str(raw.get("headline") or "").strip(),
                    summary=(str(raw.get("summary")).strip()
                             if raw.get("summary") else None),
                    url=str(raw.get("url") or ""),
                    source=str(raw.get("source") or "finnhub"),
                    published_at=published_at,
                    event_id=event_id,
                )
            )
        return out
