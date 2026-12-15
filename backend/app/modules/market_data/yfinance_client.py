"""yfinance client — daily backfill + occasional intraday checks.

yfinance is rate-limited and unreliable; we use it for:
  - Daily-bar backfill at startup if Alpaca returns < 30d of history.
  - VIX / SPY snapshot for the regime detector when Alpaca data is paused.

NEVER use this client during the active trading tick — it's a fallback only.
"""
from __future__ import annotations

import asyncio
import math
import random
from collections.abc import Iterable
from datetime import UTC, datetime

import structlog
from zoneinfo import ZoneInfo

_ET_ZONE = ZoneInfo("America/New_York")

log = structlog.get_logger("md.yfinance")

# P.45.A1 — retry policy for yfinance. Yahoo's free endpoint
# rate-limits aggressively; over a 6.5-hour DEMO run (~390 refresh
# cycles) transient 429/timeout failures are expected. A bounded
# retry with exponential backoff + jitter rides over them without
# blocking the tick loop for long.
_RETRY_ATTEMPTS = 3
_RETRY_BASE_DELAY_S = 1.5



def _frame_for_symbol(df, sym: str):
    """Select one symbol's sub-frame from a yfinance download.

    With ``group_by="ticker"`` yfinance returns MultiIndex columns
    (``("SPY", "Close")``) even for a SINGLE ticker. The old code used
    the raw frame whenever exactly one symbol was requested, so every
    ``row.get("Close")`` missed its key and produced a NaN close — which
    silently broke the VIX regime input and the SPY analytics benchmark
    (both fetch exactly one symbol). Select by ticker whenever the frame
    is MultiIndexed, regardless of how many symbols were requested.
    """
    cols = getattr(df, "columns", None)
    if cols is not None and getattr(cols, "nlevels", 1) > 1:
        try:
            if sym in set(cols.get_level_values(0)):
                return df[sym]
        except Exception:  # pragma: no cover - defensive
            pass
    return df


class YFinanceClient:
    def __init__(self) -> None:
        try:
            import yfinance as yf  # type: ignore[import-not-found]
            self._yf = yf
            self._available = True
        except ImportError:  # pragma: no cover
            log.warning("yfinance.unavailable")
            self._yf = None
            self._available = False

    async def _download_with_retry(self, **kwargs):
        """P.45.A1 — `yf.download` with bounded exponential backoff.

        Returns the DataFrame on success, or None when every attempt
        fails (callers then degrade to {} / synthetic). Total wall
        time is bounded (~1.5 + 3 + jitter ≈ < 8s worst case) so a
        refresh cycle never wedges the broker poll loop.
        """
        if self._yf is None:
            return None
        last_err: Exception | None = None
        for attempt in range(_RETRY_ATTEMPTS):
            try:
                return await asyncio.to_thread(self._yf.download, **kwargs)
            except Exception as e:  # noqa: BLE001 — yfinance raises broadly
                last_err = e
                if attempt < _RETRY_ATTEMPTS - 1:
                    delay = _RETRY_BASE_DELAY_S * (2 ** attempt)
                    delay += random.uniform(0.0, 1.0)  # jitter
                    await asyncio.sleep(delay)
        log.warning("yfinance.download_exhausted", err=str(last_err))
        return None

    async def daily(
        self, symbols: Iterable[str], lookback_days: int = 90
    ) -> dict[str, list[dict]]:
        if not self._available or self._yf is None:
            return {}
        sym_list = list(symbols)
        period = self._period_str(lookback_days)
        df = await self._download_with_retry(
            tickers=sym_list,
            period=period,
            interval="1d",
            progress=False,
            group_by="ticker",
            threads=False,
            # P.45.A4 — pin auto_adjust so a future yfinance default
            # change can't silently shift historical prices.
            auto_adjust=False,
        )
        if df is None:
            return {}

        out: dict[str, list[dict]] = {}
        if df is None or df.empty:
            return out

        for sym in sym_list:
            try:
                sub = _frame_for_symbol(df, sym)
                rows = []
                for ts, row in sub.dropna().iterrows():
                    close = float(row.get("Close", float("nan")))
                    if not math.isfinite(close) or close <= 0:
                        # A bar we cannot price is dropped, never emitted
                        # as a NaN that silently poisons every consumer.
                        continue
                    rows.append(
                        {
                            "ts": _daily_session_ts(ts),
                            "open": float(row.get("Open", float("nan"))),
                            "high": float(row.get("High", float("nan"))),
                            "low": float(row.get("Low", float("nan"))),
                            "close": close,
                            "volume": float(row.get("Volume", 0)),
                        }
                    )
                out[sym] = rows
            except Exception as e:
                log.warning("yfinance.parse_err", sym=sym, err=str(e))
                continue
        return out

    async def intraday_bars(
        self,
        symbols: Iterable[str],
        *,
        interval: str = "5m",
        lookback_days: int = 5,
    ) -> dict[str, list[dict]]:
        """P.44 — intraday bars for the DEMO real-data sandbox.

        yfinance serves keyless intraday data (`1m/5m/15m/1h`) for a
        limited recent window (5m -> ~last 60 days). Returns the same
        bar shape as `daily()`: a list of {ts, open, high, low, close,
        volume} dicts per symbol. Data is ~15 minutes delayed — fine
        for a DEMO "how profitable would this be" sandbox; the UI says
        so honestly. Returns {} on any failure so callers fall back to
        synthetic prices.
        """
        if not self._available or self._yf is None:
            return {}
        sym_list = list(symbols)
        if not sym_list:
            return {}
        # 5m intraday: yfinance caps the window; clamp to a safe range.
        days = max(1, min(lookback_days, 58))
        period = f"{days}d"
        df = await self._download_with_retry(
            tickers=sym_list,
            period=period,
            interval=interval,
            progress=False,
            group_by="ticker",
            threads=False,
            # P.45.A4 — pin auto_adjust (see daily()).
            auto_adjust=False,
        )

        out: dict[str, list[dict]] = {}
        if df is None or df.empty:
            return out

        for sym in sym_list:
            try:
                sub = _frame_for_symbol(df, sym)
                rows = []
                for ts, row in sub.dropna().iterrows():
                    close = float(row.get("Close", float("nan")))
                    if not math.isfinite(close) or close <= 0:
                        # A bar we cannot price is dropped, never emitted
                        # as a NaN that silently poisons every consumer.
                        continue
                    rows.append(
                        {
                            "ts": _to_utc(ts),
                            "open": float(row.get("Open", float("nan"))),
                            "high": float(row.get("High", float("nan"))),
                            "low": float(row.get("Low", float("nan"))),
                            "close": close,
                            "volume": float(row.get("Volume", 0)),
                        }
                    )
                out[sym] = rows
            except Exception as e:
                log.warning("yfinance.intraday_parse_err", sym=sym, err=str(e))
                continue
        return out

    async def vix(self) -> float | None:
        bars = await self.daily(["^VIX"], lookback_days=5)
        rows = bars.get("^VIX", [])
        if not rows:
            return None
        return rows[-1]["close"]

    async def earnings_calendar(
        self, symbols: Iterable[str]
    ) -> list[dict]:
        """P.45.B1 — keyless earnings calendar for the DEMO sandbox.

        Returns Finnhub-shaped rows `{"symbol", "date", "hour"}` so
        `EarningsShortVolStrategy` can run without a Finnhub key.
        yfinance's per-ticker earnings API is unofficial + flaky, so
        this is strictly BEST-EFFORT: every per-ticker lookup is
        wrapped, a failure yields no rows for that symbol, and the
        whole method returns `[]` rather than raising. Earnings are
        sparse — most days this is legitimately empty.

        Results are cached for 6 hours (earnings dates do not change
        intraday) so the per-tick strategy call never hammers Yahoo.
        """
        if not self._available or self._yf is None:
            return []
        sym_list = sorted({s.upper() for s in symbols})
        if not sym_list:
            return []
        # P.101 C12 — cache PER SYMBOL. The old cache held one entry keyed
        # by the whole symbol set, so two callers asking for different sets
        # (the strategy's universe vs. the held names) evicted each other
        # and every call re-fetched every ticker from Yahoo.
        cache = getattr(self, "_earnings_by_symbol", None)
        if cache is None:
            cache = {}
            self._earnings_by_symbol = cache
        now_ts = datetime.now(UTC).timestamp()
        fresh: dict[str, list[dict]] = {}
        missing: list[str] = []
        for sym in sym_list:
            hit = cache.get(sym)
            if hit is not None and now_ts < hit[0]:
                fresh[sym] = hit[1]
            else:
                missing.append(sym)
        if not missing:
            return [r for sym in sym_list for r in fresh[sym]]

        def _fetch() -> dict[str, tuple[bool, list[dict]]]:
            by_sym: dict[str, tuple[bool, list[dict]]] = {}
            for sym in missing:
                rows: list[dict] = []
                try:
                    tk = self._yf.Ticker(sym)
                    df = tk.get_earnings_dates(limit=8)
                except Exception:
                    by_sym[sym] = (False, rows)
                    continue
                by_sym[sym] = (True, rows)
                if df is None or getattr(df, "empty", True):
                    continue
                try:
                    for ts in df.index:
                        dt = (
                            ts.to_pydatetime()
                            if hasattr(ts, "to_pydatetime")
                            else ts
                        )
                        rows.append(
                            {
                                "symbol": sym,
                                "date": dt.strftime("%Y-%m-%d"),
                                # yfinance gives a time; map to Finnhub's
                                # bmo/amc bucket so _parse_event_dt works.
                                "hour": "bmo" if dt.hour < 12 else "amc",
                            }
                        )
                except Exception:
                    continue
            return by_sym

        try:
            fetched = await asyncio.to_thread(_fetch)
        except Exception as e:
            log.warning("yfinance.earnings_calendar_err", err=str(e))
            fetched = {}
        for sym, (ok, rows) in fetched.items():
            # a successful lookup holds 6h; a failed one only 30 min, so a
            # transient Yahoo error can't hide earnings for a whole session
            cache[sym] = (now_ts + (6 * 3600 if ok else 1800), rows)
            fresh[sym] = rows
        if len(cache) > 512:
            for k in sorted(cache, key=lambda k: cache[k][0])[: len(cache) - 512]:
                cache.pop(k, None)
        return [r for sym in sym_list for r in fresh.get(sym, [])]

    @staticmethod
    def _period_str(days: int) -> str:
        if days <= 7:
            return "7d"
        if days <= 30:
            return "1mo"
        if days <= 90:
            return "3mo"
        if days <= 180:
            return "6mo"
        if days <= 365:
            return "1y"
        if days <= 730:
            return "2y"
        # P.77.B2 — the ladder used to CAP at "2y" for any larger request,
        # which silently truncated every "5-year" daily-replay backtest to
        # ~2 years of bars (and, after a 200-bar warmup, ~13 effective
        # months of trades) while the report claimed the full window. The
        # live app's daily cache asks for 420 days (unchanged: "2y"); only
        # genuinely long backtest requests reach the new rungs.
        if days <= 1825:
            return "5y"
        if days <= 3650:
            return "10y"
        return "max"


def _daily_session_ts(ts: object) -> datetime:
    """P.97 post-ship audit — stamp a DAILY bar at ET midnight of its
    session, not UTC midnight.

    yfinance returns a daily index as a NAIVE exchange-local midnight
    (`ignore_tz=True`). `_to_utc` stamped that naive value as UTC
    midnight, which `_to_et` then turned into 19:00/20:00 ET of the
    PREVIOUS calendar day — so every consumer that derives the SESSION
    date from the bar's ET date (ORB's prior-day ATR filter, prior_close)
    was off by one day: today's FORMING bar passed as "prior", and the
    A2 units fix measured the very gap it was judging. Alpaca's daily bars
    are stamped 04:00/05:00Z (ET midnight); this makes yfinance match.
    """
    if hasattr(ts, "tz_localize") and getattr(ts, "tzinfo", None) is None:
        try:
            return _to_utc(ts.tz_localize(_ET_ZONE))
        except Exception:  # noqa: BLE001 — fall back to the old behaviour
            return _to_utc(ts)
    if isinstance(ts, datetime) and ts.tzinfo is None:
        return _to_utc(ts.replace(tzinfo=_ET_ZONE))
    return _to_utc(ts)


def _to_utc(ts: object) -> datetime:
    """Convert pandas Timestamp/datetime to tz-aware UTC datetime."""
    if hasattr(ts, "to_pydatetime"):
        dt = ts.to_pydatetime()  # type: ignore[no-any-return]
    elif isinstance(ts, datetime):
        dt = ts
    else:
        dt = datetime.fromisoformat(str(ts))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)
