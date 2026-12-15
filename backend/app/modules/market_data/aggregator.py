"""MarketData facade — single seam between the engine and external data.

Consolidates Alpaca + yfinance + Finnhub + Anthropic + Flexis behind one
typed interface. Owns:
  - per-symbol RingBufferStore (5m / 15m / 1h)
  - daily-bar cache with 1-hour TTL
  - streaming WilderATR(14) per symbol on the 5-min timeframe
  - VWAP + relative-volume helpers used by F3, F4

All quote / bar paths funnel through here. Signal factors call into the
facade — they never touch broker SDKs directly.
"""
from __future__ import annotations

import time
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import structlog

from app.modules.market_data.alpaca_client import AlpacaClient
from app.modules.market_data.anthropic_client import AnthropicClient
from app.modules.market_data.finnhub_client import FinnhubClient
from app.modules.market_data.flexis_client import FlexisClient
from app.modules.market_data.models import Bar, Quote
from app.modules.market_data.ring import RingBufferStore
from app.modules.market_data.yfinance_client import YFinanceClient
from app.modules.risk.atr import WilderATR

log = structlog.get_logger("md.facade")

ET = ZoneInfo("America/New_York")
DAILY_CACHE_TTL_S = 3600  # 1 hour
QUOTE_CACHE_TTL_S = 1.0   # 1 second — cheap deduplication for hot ticks
# P.53 — Alpaca's free data plan caps websocket bar subscriptions at ~30
# symbols; exceeding it gets extra subscriptions silently rejected
# upstream. Observability only — we still forward the full union.
WS_SYMBOL_CAP_WARN = 30


@dataclass
class _CachedDaily:
    bars: dict[str, list[Bar]]
    ts: float = field(default_factory=time.monotonic)

    def expired(self, ttl: float) -> bool:
        return time.monotonic() - self.ts > ttl


class MarketData:
    def __init__(
        self,
        *,
        alpaca: AlpacaClient,
        yfinance: YFinanceClient | None = None,
        finnhub: FinnhubClient | None = None,
        anthropic: AnthropicClient | None = None,
        flexis: FlexisClient | None = None,
    ):
        self.alpaca = alpaca
        self.yfinance = yfinance or YFinanceClient()
        self.finnhub = finnhub
        self.anthropic = anthropic
        self.flexis = flexis or FlexisClient()
        self.rings = RingBufferStore()

        # Per-symbol streaming ATR(14) computed on 5m bars.
        self._atr14: dict[str, WilderATR] = defaultdict(lambda: WilderATR(period=14))

        # Daily bar cache.
        self._daily_cache: _CachedDaily | None = None

        # P.53 — per-symbol daily-bar cache behind `prior_close` /
        # `daily_bars_cached` (SMALL_CAP_RUNNER's gap math). Populated
        # by `backfill_daily_cache`; survives the 1-hour TTL of the
        # global `_daily_cache`.
        self._daily_cache_by_symbol: dict[str, list] = {}
        # P.101 review 19 — the small-cap REST poll's last outcome (the
        # poll never raises, so its loop could not report a failure), and
        # the last daily backfill's counts (refreshed = fetched THIS call;
        # the returned count also counts entries left from earlier runs).
        self.last_poll_error: str | None = None
        self.last_poll_ok_at: datetime | None = None
        self.last_backfill: dict[str, Any] | None = None

        # P.53 — facade-owned cumulative subscription set. The broker
        # `update_bar_subscriptions` has REPLACE semantics, so the
        # facade must own the union (see `update_subscriptions`).
        self._subscribed: set[str] = set()
        self._sub_cap_warned = False

        # P.55 — symbols served by REST polling instead of the WS
        # stream (the small-cap overflow in PAPER; Alpaca's free plan
        # caps WS bar subscriptions at ~30 symbols). Members stay in
        # `_subscribed` (backfill + daily cache cover them) but are
        # excluded from every WS forward; `poll_overflow_bars()` pulls
        # their 5-min bars in one batched REST call per cycle.
        self._poll_only: set[str] = set()

        # P.55 — symbols whose daily bars could not be fetched even
        # after the yfinance per-symbol rescue (delisted tickers).
        # Surfaced so "no data" is diagnosable instead of silent.
        self.daily_unavailable: set[str] = set()

        # Most-recent quote per symbol.
        self._quote_cache: dict[str, tuple[Quote, float]] = {}

        # P.72 — per-symbol in-progress 5-minute bucket, accumulated from the
        # 1-minute bars Alpaca's live WS `bars` channel emits. Keyed by symbol
        # → {"bucket": datetime(5m-aligned), "o/h/l/c/v/vw_num/vw_den/tc"}.
        self._live_5m_agg: dict[str, dict[str, Any]] = {}

        # P.101 review 20 — websocket-fed symbols whose ring the REST rescue
        # (`poll_overflow_bars(extra=...)`) is carrying, each keyed to where
        # its own stream bars stopped (P.103: the end of the newest bar the
        # stream delivered, `_ws_stream_end`; None: none in this process).
        # The next websocket bar for the symbol clears it (`_on_live_bar`).
        self._ws_rescued: dict[str, datetime | None] = {}

        # P.103 (F1) — per websocket-fed symbol, where the newest bar the
        # STREAM itself delivered ended (a 1Min bar: ts + 1 min; a 5Min bar:
        # ts + 5 min). The only source of the stream-only ages
        # (`ws_bar_ages(stream_only=True)`, the health check): the ring also
        # holds REST-rescued and backfilled bars, and round 20 read those as
        # the stream's once a stream bar had cleared a symbol's rescue mark (a
        # resuming stream then read stopped again and wrote a second
        # DATA_FEED_DEGRADED for one outage).
        self._ws_stream_end: dict[str, datetime] = {}
        # P.103 (F1) — per websocket-fed symbol, since when this process has
        # been waiting on its stream (set when the streams start, or when a
        # symbol is subscribed after that): a symbol the stream has not
        # delivered yet is measured from here, never from a backfilled bar.
        self._ws_watch_since: dict[str, datetime] = {}
        self._streams_started_at: datetime | None = None

        # Bar handlers fan out from Alpaca's WS callback.
        self.alpaca.on_bar(self._on_live_bar)

    # ────────────────────────── Bars ──────────────────────────

    async def _on_live_bar(self, bar: Bar) -> None:
        """Push a live bar into the 5-minute ring.

        DemoBroker emits ready-made 5Min bars → push directly. A real
        AlpacaClient's WS `bars` channel emits 1Min bars (alpaca_client
        `_on_bar` hard-codes timeframe="1Min") — P.72 aggregates those into
        5-minute buckets here. Before this, every live 1Min bar was silently
        dropped, so in PAPER/LIVE the WS-subscribed core universe's 5m rings
        froze at the boot-backfill snapshot and closes()/last_bar()/vwap()/
        atr()/relative_volume() returned stale data all session — any
        LIVE-promoted intraday strategy traded off frozen bars.
        """
        # P.101 review 20 — the stream delivered for this symbol: its ring no
        # longer depends on the REST rescue. (getattr: this bookkeeping must
        # never make the stream callback drop a bar.)
        _rescued = getattr(self, "_ws_rescued", None)
        if _rescued:
            _rescued.pop(bar.symbol, None)
        # P.103 (F1) — record where the stream's own bars reach.
        self._note_stream_bar_end(
            bar.symbol, bar.ts, minutes=1 if bar.timeframe == "1Min" else 5
        )
        if bar.timeframe == "5Min":
            self.rings.push_5m(bar)
            self._update_atr(bar)
            return
        if bar.timeframe != "1Min":
            # Unknown cadence — forward as-is (defensive; shouldn't happen).
            self.rings.push_5m(bar)
            self._update_atr(bar)
            return
        self._accumulate_1m(bar)

    def _bucket_start(self, ts: datetime) -> datetime:
        """5-minute-aligned bucket start for a bar's open timestamp."""
        return ts.replace(minute=(ts.minute // 5) * 5, second=0, microsecond=0)

    def _accumulate_1m(self, bar: Bar) -> None:
        """Fold a 1-minute bar into its symbol's in-progress 5m bucket.

        A completed 5m bar is emitted (pushed to the ring + ATR) when the
        FIRST 1m bar of the NEXT bucket arrives — the standard streaming
        close-on-boundary-crossing. An out-of-order bar for an already-closed
        bucket is dropped (the ring's own late-bar guard is the backstop).
        """
        bstart = self._bucket_start(bar.ts)
        agg = self._live_5m_agg.get(bar.symbol)

        if agg is not None and agg["bucket"] != bstart:
            if bstart > agg["bucket"]:
                # Boundary crossed forward → finalize + emit the closed bucket.
                self._emit_5m(bar.symbol, agg)
                agg = None
            else:
                # Stale bar for an older/closed bucket — drop it.
                return

        if agg is None:
            self._live_5m_agg[bar.symbol] = {
                "bucket": bstart,
                "o": bar.open, "h": bar.high, "l": bar.low, "c": bar.close,
                "v": bar.volume,
                # Volume-weighted vwap accumulators; if any 1m bar lacks a
                # vwap we can't compute a faithful 5m vwap → leave it None.
                "vw_num": (bar.vwap * bar.volume) if bar.vwap is not None else None,
                "vw_den": bar.volume if bar.vwap is not None else None,
                "tc": bar.trade_count or 0,
            }
            return

        # Same bucket → merge.
        agg["h"] = max(agg["h"], bar.high)
        agg["l"] = min(agg["l"], bar.low)
        agg["c"] = bar.close
        agg["v"] += bar.volume
        agg["tc"] += bar.trade_count or 0
        if agg["vw_num"] is not None and bar.vwap is not None:
            agg["vw_num"] += bar.vwap * bar.volume
            agg["vw_den"] += bar.volume
        else:
            agg["vw_num"] = None  # a missing vwap taints the whole bucket
            agg["vw_den"] = None

    def _emit_5m(self, symbol: str, agg: dict[str, Any]) -> None:
        vwap = (
            (agg["vw_num"] / agg["vw_den"])
            if agg["vw_num"] is not None and agg["vw_den"]
            else None
        )
        bar = Bar(
            symbol=symbol,
            timeframe="5Min",
            ts=agg["bucket"],
            open=agg["o"], high=agg["h"], low=agg["l"], close=agg["c"],
            volume=agg["v"],
            vwap=vwap,
            trade_count=agg["tc"] or None,
        )
        self.rings.push_5m(bar)
        self._update_atr(bar)

    def _note_stream_bar_end(
        self, symbol: str, ts: datetime, *, minutes: int
    ) -> None:
        """P.103 (F1) — a bar the websocket STREAM delivered ended at ts +
        `minutes`: record how far the stream's own bars reach. Only the
        stream callback calls this (never the REST poll or a backfill).
        Never raises: a stream callback must not drop a bar over
        bookkeeping."""
        try:
            ends = getattr(self, "_ws_stream_end", None)
            if ends is None:
                ends = {}
                self._ws_stream_end = ends
            t = ts if ts.tzinfo else ts.replace(tzinfo=UTC)
            end = t + timedelta(minutes=minutes)
            prev = ends.get(symbol)
            if prev is None or end > prev:
                ends[symbol] = end
        except Exception:  # noqa: BLE001
            pass

    def _update_atr(
        self, bar: Bar, *, complete_before: datetime | None = None
    ) -> None:
        """Fold a 5-min bar into the symbol's ATR(14).

        P.101 review 20 — each 5-min bucket is counted ONCE: the REST poll
        re-pushes the newest bar every minute, and every re-push used to add
        another true-range observation (a probe of the real poll read about
        half the true ATR, which loosened SMALL_CAP_RUNNER's range/ATR entry
        gate and shrank ATR-derived brackets). ``complete_before``: a REST /
        backfill bar that has not ended by then is still forming and is not
        counted yet (its completed version is, once)."""
        seen = getattr(self, "_atr_last_ts", None)
        if seen is None:
            seen = {}
            self._atr_last_ts = seen
        ts = bar.ts if bar.ts.tzinfo else bar.ts.replace(tzinfo=UTC)
        last = seen.get(bar.symbol)
        if last is not None and ts <= last:
            return
        if complete_before is not None:
            cb = (
                complete_before
                if complete_before.tzinfo
                else complete_before.replace(tzinfo=UTC)
            )
            if ts + timedelta(minutes=5) > cb:
                return
        atr = self._atr14[bar.symbol]
        atr.push(bar.high, bar.low, bar.close)
        seen[bar.symbol] = ts

    async def backfill(
        self, symbols: Iterable[str], *, lookback_days: int = 10
    ) -> None:
        """Fetch the last N days of 5-min bars for the universe."""
        sym_list = list(symbols)
        if not sym_list:
            return
        from datetime import timedelta

        end = datetime.now(UTC)
        start = end - timedelta(days=lookback_days)
        try:
            data = await self.alpaca.bars(
                sym_list, timeframe="5Min", start=start, end=end
            )
        except Exception as e:
            log.warning("md.backfill_alpaca_err", err=str(e))
            return
        for sym, bars in data.items():
            ring = self.rings.get(sym)
            for b in bars:
                ring.push_5m(b)
                self._update_atr(b, complete_before=end)
        log.info(
            "md.backfill_done",
            symbols=len(sym_list),
            total_bars=sum(len(v) for v in data.values()),
        )

    async def backfill_intraday_yfinance(
        self,
        symbols: Iterable[str],
        *,
        interval: str = "5m",
        lookback_days: int = 5,
    ) -> int:
        """P.44 — ingest keyless 5-min bars from yfinance into the ring
        buffers. This is what lets DEMO mode run the real strategies
        against real market prices with no Alpaca account.

        Safe to call repeatedly (e.g. a 60-second refresh cron):
        `RingBuffer.push_5m` rejects bars older than the last and
        de-dupes the equal-ts bar, so re-pushing the full intraday
        window only appends genuinely-new bars. Returns the number of
        bars handed to the rings (pre-dedup count, for logging)."""
        sym_list = list(symbols)
        if not sym_list:
            return 0
        data = await self.yfinance.intraday_bars(
            sym_list, interval=interval, lookback_days=lookback_days
        )
        total = 0
        for sym, rows in data.items():
            ring = self.rings.get(sym)
            for row in rows:
                bar = Bar(
                    symbol=sym,
                    timeframe="5Min",
                    ts=row["ts"],
                    open=row["open"],
                    high=row["high"],
                    low=row["low"],
                    close=row["close"],
                    volume=row["volume"],
                )
                ring.push_5m(bar)
                self._update_atr(bar, complete_before=datetime.now(UTC))
            total += len(rows)
        log.info(
            "md.backfill_intraday_yfinance",
            symbols=len(sym_list),
            bars=total,
        )
        return total

    async def daily(
        self, symbols: Iterable[str], *, lookback_days: int = 30
    ) -> dict[str, list[Bar]]:
        if self._daily_cache and not self._daily_cache.expired(DAILY_CACHE_TTL_S):
            return self._daily_cache.bars
        try:
            data = await self.alpaca.daily(symbols, lookback_days=lookback_days)
        except Exception as e:
            log.warning("md.daily_alpaca_err_falling_back", err=str(e))
            data = {}
        if not data:
            # Fallback to yfinance for daily.
            yf_data = await self.yfinance.daily(symbols, lookback_days=lookback_days)
            data = {
                sym: [
                    Bar(
                        symbol=sym,
                        timeframe="1Day",
                        ts=row["ts"],
                        open=row["open"],
                        high=row["high"],
                        low=row["low"],
                        close=row["close"],
                        volume=row["volume"],
                    )
                    for row in rows
                ]
                for sym, rows in yf_data.items()
            }
        self._daily_cache = _CachedDaily(bars=data)
        return data

    # ────────────────── P.53 — per-symbol daily cache ──────────────────

    async def backfill_daily_cache(
        self, symbols: Iterable[str], *, lookback_days: int = 10
    ) -> int:
        """Fetch daily bars for `symbols` (via `daily()`'s alpaca →
        yfinance fallback machinery) and MERGE them into the per-symbol
        cache behind `prior_close` / `daily_bars_cached`. Returns the
        number of requested symbols that ended up cached. Never raises —
        failures log a warning and return whatever succeeded."""
        sym_list = list(dict.fromkeys(symbols))
        if not sym_list:
            return 0
        refreshed: set[str] = set()
        data: dict[str, list] = {}
        try:
            data = await self.daily(sym_list, lookback_days=lookback_days)
            missing = [s for s in sym_list if not data.get(s)]
            if missing:
                # The global 1-hour-TTL cache may have been primed with
                # a different universe — bust it once and refetch so
                # the full requested list is covered.
                self._daily_cache = None
                data = await self.daily(
                    sym_list, lookback_days=lookback_days
                )
        except Exception as e:
            log.warning("md.backfill_daily_cache_err", err=str(e))
        for sym, bars in data.items():
            if bars:
                self._daily_cache_by_symbol[sym] = list(bars)
                refreshed.add(sym)

        # P.55 — per-symbol yfinance rescue. `daily()`'s whole-dict
        # fallback only fires when Alpaca returns NOTHING; symbols that
        # are individually missing (IEX gaps) never got a second
        # chance. Symbols still missing after the rescue are flagged
        # `daily_unavailable` (delisted tickers) so the "no data"
        # condition is diagnosable instead of silent.
        # P.101 review 19 — "still missing" means not refreshed by THIS
        # call: an entry left from an earlier run is stale, not fresh.
        still_missing = [s for s in sym_list if s not in refreshed]
        if still_missing:
            try:
                yf_rows = await self.yfinance.daily(
                    still_missing, lookback_days=lookback_days
                )
                for sym, rows in (yf_rows or {}).items():
                    if rows:
                        refreshed.add(sym)
                        self._daily_cache_by_symbol[sym] = [
                            Bar(
                                symbol=sym,
                                timeframe="1Day",
                                ts=row["ts"],
                                open=row["open"],
                                high=row["high"],
                                low=row["low"],
                                close=row["close"],
                                volume=row["volume"],
                            )
                            for row in rows
                        ]
            except Exception as e:
                log.warning("md.daily_rescue_err", err=str(e))
        dead = {
            s for s in sym_list if not self._daily_cache_by_symbol.get(s)
        }
        new_dead = dead - self.daily_unavailable
        self.daily_unavailable |= dead
        # A later successful fetch clears the flag.
        self.daily_unavailable -= {
            s for s in sym_list if self._daily_cache_by_symbol.get(s)
        }
        if new_dead:
            log.warning(
                "md.daily_unavailable",
                symbols=sorted(new_dead),
                hint="no daily bars from any source — possibly delisted",
            )

        cached = sum(
            1 for s in sym_list if self._daily_cache_by_symbol.get(s)
        )
        self.last_backfill = {
            "at": datetime.now(UTC).isoformat(),
            "requested": len(sym_list),
            "refreshed": len(refreshed & set(sym_list)),
            "cached": cached,
            "not_refreshed": sorted(set(sym_list) - refreshed)[:50],
        }
        log.info(
            "md.backfill_daily_cache",
            requested=len(sym_list),
            cached=cached,
        )
        return cached

    def daily_bars_cached(self, symbol: str, n: int = 2) -> list:
        """Tail of the per-symbol daily cache (empty list when unknown).
        This is the exact fallback getter SMALL_CAP_RUNNER probes."""
        bars = self._daily_cache_by_symbol.get(symbol) or []
        if n <= 0:
            return []
        return list(bars[-n:])

    def prior_close(self, symbol: str) -> float | None:
        """Close of the most recent cached daily bar strictly BEFORE
        today's ET date. Date-aware on purpose: pre-market the latest
        cached bar already IS yesterday, so a blind `bars[-2]` would
        skip back one day too far."""
        bars = self._daily_cache_by_symbol.get(symbol)
        if not bars:
            return None
        today_et = datetime.now(ET).date()
        for bar in reversed(bars):
            ts, close = self._bar_ts_close(bar)
            if ts is None or close is None:
                continue
            if isinstance(ts, datetime):
                bar_date = (
                    ts.astimezone(ET).date()
                    if ts.tzinfo is not None
                    else ts.date()
                )
            elif isinstance(ts, date):
                bar_date = ts
            else:
                continue
            if bar_date < today_et:
                try:
                    return float(close)
                except (TypeError, ValueError):
                    return None
        return None

    @staticmethod
    def _bar_ts_close(bar) -> tuple:
        """Extract (ts, close) from a daily bar that may be a `Bar`
        object or a plain dict (yfinance rows)."""
        if isinstance(bar, dict):
            return bar.get("ts"), bar.get("close")
        return getattr(bar, "ts", None), getattr(bar, "close", None)

    async def quote(self, symbol: str) -> Quote | None:
        cached = self._quote_cache.get(symbol)
        if cached and time.monotonic() - cached[1] < QUOTE_CACHE_TTL_S:
            return cached[0]
        q = await self.alpaca.get_quote(symbol)
        if q is not None:
            self._quote_cache[symbol] = (q, time.monotonic())
        return q

    # ────────────────────────── Indicators ──────────────────────────

    def atr(self, symbol: str) -> float | None:
        """Streaming ATR(14) on 5-minute bars."""
        return self._atr14[symbol].value

    def vwap(self, symbol: str, timeframe: str = "5Min") -> float | None:
        ring = self.rings.get(symbol)
        bars = list(ring.bars_5m if timeframe == "5Min" else ring._select(timeframe))
        if not bars:
            return None
        num = 0.0
        den = 0.0
        for b in bars:
            tp = (b.high + b.low + b.close) / 3.0
            num += tp * b.volume
            den += b.volume
        if den <= 0:
            return None
        return num / den

    def relative_volume(
        self, symbol: str, *, lookback: int = 20, timeframe: str = "5Min"
    ) -> float | None:
        """Current bar volume vs trailing-20 mean. Returns ratio (1.0 = avg)."""
        ring = self.rings.get(symbol)
        vols = ring.volumes(timeframe)
        if len(vols) < lookback + 1:
            return None
        cur = vols[-1]
        prior = vols[-lookback - 1 : -1]
        avg = sum(prior) / lookback
        if avg <= 0:
            return None
        return cur / avg

    def closes(self, symbol: str, *, timeframe: str = "5Min") -> list[float]:
        return self.rings.get(symbol).closes(timeframe)

    def last_bar(self, symbol: str, *, timeframe: str = "5Min") -> Bar | None:
        return self.rings.get(symbol).last(timeframe)

    # ────────────── P.55 — SMALL_CAP_RUNNER getters ──────────────
    # The strategy probes these via getattr since P.47; none existed,
    # so its breakout-confirm gate (needs the prior 5-min bar) and
    # RVOL gate (needs ≥5 prior days of bars) hard-skipped every
    # symbol in every mode. All three read the 5-min ring, ET-date-
    # aware, and never raise.

    def recent_bars(self, symbol: str, n: int = 2) -> list[Bar]:
        """Tail of the symbol's 5-min ring (oldest→newest); [] when
        unknown or n <= 0."""
        if n <= 0:
            return []
        bars = self.rings.get(symbol).bars_5m
        return list(bars)[-n:]

    def today_bars(self, symbol: str) -> list[Bar]:
        """The symbol's 5-min bars whose ET date == today (ET)."""
        today_et = datetime.now(ET).date()
        return [
            b
            for b in self.rings.get(symbol).bars_5m
            if b.ts.astimezone(ET).date() == today_et
        ]

    def historical_intraday_bars(
        self, symbol: str, days: int = 20
    ) -> list[Bar]:
        """5-min bars from ET days strictly BEFORE today, up to `days`
        distinct days back (best-effort; bounded by ring capacity —
        ~9 trading days at CAP_5M=700). Feeds `compute_rvol`'s
        time-of-day baseline."""
        today_et = datetime.now(ET).date()
        cutoff = today_et - timedelta(days=max(1, days))
        return [
            b
            for b in self.rings.get(symbol).bars_5m
            if cutoff <= b.ts.astimezone(ET).date() < today_et
        ]

    # ───────── P.101 review 19 — websocket-fed bar freshness ─────────
    # The feed watchdog read the broker's last-bar stamp, which any REST
    # fetch sets (the small-cap poll runs every minute), so a websocket
    # stream that delivered nothing left the core symbols frozen while the
    # feed read healthy. These read the rings the strategies read. Review 20
    # - the REST rescue refills those rings too, so the health check asks
    # for the stream's own bars (`stream_only=True`).

    def ws_bound_symbols(self) -> list[str]:
        """Subscribed symbols served by the websocket stream (not the
        REST poll)."""
        return sorted(self._subscribed - self._poll_only)

    def ws_bar_ages(
        self,
        now: datetime | None = None,
        *,
        since: datetime | None = None,
        stream_only: bool = False,
    ) -> dict[str, float | None]:
        """Per websocket-fed symbol, seconds since its last 5-min bar ENDED
        (bar ts + 5 min), or since `since` when that is later (today's open:
        yesterday's last bar is not 'stale' at 9:31). None when the symbol
        has no bar at all. Never raises.

        P.101 review 20 / P.103 (F1) — `stream_only`: measured only from
        the bars the websocket STREAM delivered in this process (a 1-min bar
        from its end; never a REST-rescued or backfilled ring bar); a symbol
        the stream has not delivered yet is measured from when this process
        began waiting on it (None before the streams start). The health
        check reads the stream (`stream_only`); the rescue reads the rings
        the strategies read (the default). P.103 (feed#1) — `since` clamps
        only once it has come: before the open no symbol reads 0 s old."""
        now = now or datetime.now(UTC)
        out: dict[str, float | None] = {}
        stream_ends = getattr(self, "_ws_stream_end", None) or {}
        watch_since = getattr(self, "_ws_watch_since", None) or {}
        for sym in self.ws_bound_symbols():
            if stream_only:
                # P.103 (F1) — only the stream's own bars, else since this
                # process began waiting on the stream.
                ref = stream_ends.get(sym) or watch_since.get(sym)
                if ref is None:
                    out[sym] = None
                    continue
            else:
                try:
                    last = self.rings.get(sym).last("5Min")
                except Exception:  # noqa: BLE001
                    last = None
                if last is None:
                    out[sym] = None
                    continue
                ts = last.ts if last.ts.tzinfo else last.ts.replace(tzinfo=UTC)
                ref = ts + timedelta(minutes=5)
            # P.103 (feed#1) — only an open that has come: before it (the
            # night, a weekend) the clamp read every symbol as 0 s old.
            if since is not None and ref < since <= now:
                ref = since
            out[sym] = max(0.0, (now - ref).total_seconds())
        return out

    def newest_stream_bar_end(self) -> datetime | None:
        """P.103 — where the newest bar the websocket stream delivered in
        this process (for any websocket-fed symbol) ended; None when it has
        delivered none. Never raises."""
        try:
            ends = getattr(self, "_ws_stream_end", None) or {}
            ws = set(self.ws_bound_symbols())
            vals = [e for s, e in ends.items() if s in ws]
            return max(vals) if vals else None
        except Exception:  # noqa: BLE001
            return None

    def adopt_stream_history(
        self,
        stream_end: dict[str, datetime] | None,
        watch_since: dict[str, datetime] | None,
    ) -> None:
        """P.103 (F1b) — carry the stream record of the MarketData this one
        replaces (an in-app Restart, a mode switch, saving a key): where the
        stream's own bars reached, and since when each symbol was waited on.
        Without it the rebuilt instance measured a stream that was already
        dead from the rebuild, read it healthy for 10 minutes, wrote a
        DATA_FEED_RECOVERED that closed the outage's incident, then a new
        DATA_FEED_DEGRADED (a page in LIVE). Keeps the later end and the
        earlier wait. Call before `start()`. Never raises.

        P.103 round 22 (feed#0) — an end later than now (60 s allowed for
        clock skew) is not a stream bar that has arrived; it is dropped.
        P.103 round 23 (feed#2) — clamped to now instead. Dropping it kept the
        symbol's old watch time, so on a PC clock more than a minute behind
        the exchange (every real end "in the future") a rebuild read a live
        stream as silent since the open: a false DATA_FEED_DEGRADED. Clamped,
        such an end reads fresh at the rebuild and ages from there, so a bogus
        future end can hide a dead stream for at most the 10-minute window."""
        try:
            _now = datetime.now(UTC)
            for sym, end in (stream_end or {}).items():
                if end > _now:
                    end = _now
                prev = self._ws_stream_end.get(sym)
                if prev is None or end > prev:
                    self._ws_stream_end[sym] = end
            for sym, since in (watch_since or {}).items():
                prev = self._ws_watch_since.get(sym)
                if prev is None or since < prev:
                    self._ws_watch_since[sym] = since
        except Exception:  # noqa: BLE001
            pass

    def stream_bar_seen(self) -> bool:
        """P.103 (C1) — True once the websocket stream has delivered a bar
        for a websocket-fed symbol in this process."""
        return self.newest_stream_bar_end() is not None

    def stale_ws_symbols(
        self,
        *,
        max_age_s: float,
        now: datetime | None = None,
        since: datetime | None = None,
    ) -> list[str]:
        """Websocket-fed symbols with no 5-min bar ending in the last
        `max_age_s` seconds (or none at all)."""
        return sorted(
            s for s, a in self.ws_bar_ages(now, since=since).items()
            if a is None or a > max_age_s
        )

    def ws_rescued_symbols(self) -> list[str]:
        """P.101 review 20 — websocket-fed symbols whose ring the REST
        rescue is carrying (no stream bar for them since it started)."""
        ws = set(self.ws_bound_symbols())
        return sorted(s for s in self._ws_rescued if s in ws)

    # ────────────────────────── Lifecycle ──────────────────────────

    def mark_poll_only(self, symbols: Iterable[str]) -> None:
        """P.55 — exclude `symbols` from every WS forward; they are
        served by `poll_overflow_bars()` instead. Call BEFORE
        `start()` (lifespan + both soft_restart branches do)."""
        self._poll_only |= set(symbols)

    async def start(self, *, symbols: Iterable[str]) -> None:
        sym_list = list(symbols)
        # P.53 — seed the cumulative subscription set so later
        # `update_subscriptions` unions never drop the boot universe.
        self._subscribed |= set(sym_list)
        self._warn_if_over_ws_cap()
        await self.backfill(sym_list)
        # P.55 — poll-only symbols never enter the WS stream (free-plan
        # ~30-symbol cap); they were still backfilled above.
        ws_syms = sorted(set(sym_list) - self._poll_only)
        # P.103 (F1) — from now a websocket symbol with no stream bar is
        # measured from here (not from the backfill just pushed).
        _started = datetime.now(UTC)
        self._streams_started_at = _started
        for _s in ws_syms:
            self._ws_watch_since.setdefault(_s, _started)
        await self.alpaca.start_streams(bar_symbols=ws_syms)
        log.info(
            "md.started",
            symbols=len(sym_list),
            ws=len(ws_syms),
            poll_only=len(self._poll_only & set(sym_list)),
        )

    async def update_subscriptions(self, symbols: Iterable[str]) -> None:
        # P.53 — ADDITIVE union semantics. The broker-level
        # `update_bar_subscriptions` REPLACES the whole subscription
        # set; five strategy warmups each calling this with only their
        # own universe meant the LAST warmup won and silently
        # unsubscribed everyone else's symbols. The facade owns the
        # cumulative set and always forwards the full union — broker
        # replace semantics stay untouched. P.55 — minus the
        # poll-only set (REST-served).
        self._subscribed |= set(symbols)
        self._warn_if_over_ws_cap()
        # P.103 (F1) — a symbol subscribed after the streams started is
        # waited on from its subscription.
        if getattr(self, "_streams_started_at", None) is not None:
            _now = datetime.now(UTC)
            for _s in set(symbols) - self._poll_only:
                self._ws_watch_since.setdefault(_s, _now)
        await self.alpaca.update_bar_subscriptions(
            sorted(self._subscribed - self._poll_only)
        )

    async def poll_overflow_bars(
        self, *, lookback_minutes: int = 20, extra: Iterable[str] = ()
    ) -> int:
        """P.55 — one batched REST `bars()` call for the poll-only
        symbols → push into the rings (the ring de-dupes by ts, so
        window overlap across cycles is safe). Returns the number of
        bars handed to the rings. Never raises.

        P.101 review 19 — `extra`: websocket-fed symbols whose stream bars
        stopped, fetched in the same call."""
        syms = sorted((self._poll_only & self._subscribed) | set(extra or ()))
        if not syms:
            return 0
        end = datetime.now(UTC)
        start = end - timedelta(minutes=lookback_minutes)
        try:
            data = await self.alpaca.bars(
                syms, timeframe="5Min", start=start, end=end
            )
        except Exception as e:
            log.warning("md.poll_overflow_err", err=str(e))
            self.last_poll_error = (str(e) or type(e).__name__)[:200]
            return 0
        self.last_poll_error = None
        self.last_poll_ok_at = datetime.now(UTC)
        ws_bound = self._subscribed - self._poll_only
        total = 0
        for sym, bars in (data or {}).items():
            ring = self.rings.get(sym)
            for b in bars:
                # The fetch window overlaps the previous cycle (and the
                # boot backfill) on purpose; skip bars the ring already
                # holds BEFORE pushing — push_5m logs a WARN per
                # out-of-order bar, which was ~120 log lines/min across
                # 40 polled symbols. Equal-ts passes through (push_5m
                # replaces it — the still-forming bar updates).
                if ring.bars_5m and b.ts < ring.bars_5m[-1].ts:
                    continue
                if sym in ws_bound and sym not in self._ws_rescued:
                    # P.101 review 20 — the first REST bar into this
                    # websocket-fed ring: note where its stream stopped.
                    # P.103 (F1) — from the stream's own bars, never the
                    # ring's newest (after a resume that was a REST bar).
                    self._ws_rescued[sym] = (
                        getattr(self, "_ws_stream_end", None) or {}
                    ).get(sym)
                ring.push_5m(b)
                self._update_atr(b, complete_before=end)
                total += 1
        return total

    def _warn_if_over_ws_cap(self) -> None:
        """P.53 — one-time WARN when the WS-bound set exceeds the
        free-plan websocket symbol cap on a REAL AlpacaClient.
        Observability only; we never trim the set ourselves. P.55 —
        counts only WS-bound symbols (poll-only are REST-served)."""
        if (
            not self._sub_cap_warned
            and len(self._subscribed - self._poll_only) > WS_SYMBOL_CAP_WARN
            and type(self.alpaca).__name__ == "AlpacaClient"
        ):
            self._sub_cap_warned = True
            log.warning(
                "md.ws_symbol_cap_exceeded",
                subscribed=len(self._subscribed - self._poll_only),
                cap=WS_SYMBOL_CAP_WARN,
                hint=(
                    "Alpaca free-plan websocket caps bar subscriptions; "
                    "symbols beyond the cap may be silently rejected upstream"
                ),
            )

    async def stop(self) -> None:
        # P.101 review 11 — the Finnhub client is injected and shared (the
        # event router, the orchestrator and the MarketData a soft_restart
        # builds all hold it), so it is not closed here; lifespan closes it
        # once at shutdown.
        await self.alpaca.stop_streams()
        log.info("md.stopped")
