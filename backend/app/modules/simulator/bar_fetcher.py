"""Historical bar fetcher with parquet cache.

Pulls 5-minute bars from Alpaca Historical Data API and caches them in
`data/backtest/bars/{SYMBOL}/{YYYY-MM}.parquet` to avoid hammering the
broker on repeated backtests.

Per pivot plan §P.A.2: replaces the simulator's `_synthetic_history()`.
"""
from __future__ import annotations

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import structlog

log = structlog.get_logger("simulator.bar_fetcher")
DEFAULT_CACHE_ROOT = Path("data/backtest/bars")


@dataclass(slots=True)
class CachedBar:
    ts: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float


class BarFetcher:
    """Fetches + caches historical 5-min bars."""

    def __init__(
        self,
        *,
        alpaca,
        cache_root: Path = DEFAULT_CACHE_ROOT,
    ):
        self.alpaca = alpaca
        self.cache_root = cache_root
        self.cache_root.mkdir(parents=True, exist_ok=True)

    async def fetch(
        self,
        symbol: str,
        *,
        start: datetime,
        end: datetime,
        timeframe: str = "5Min",
    ) -> list[CachedBar]:
        """Return all bars between [start, end] inclusive — cached or fresh."""
        cached = self._load_cache(symbol, start, end)
        if cached:
            log.debug("bar_fetch.cache_hit", symbol=symbol, n=len(cached))
            return cached

        if self.alpaca is None:
            log.warning("bar_fetch.no_alpaca_client", symbol=symbol)
            return []

        try:
            data = await self.alpaca.bars(
                [symbol], timeframe=timeframe, start=start, end=end
            )
        except Exception as e:
            log.warning("bar_fetch.alpaca_err", symbol=symbol, err=str(e))
            return []

        bars = data.get(symbol, [])
        cached_bars = [
            CachedBar(
                ts=b.ts,
                open=b.open,
                high=b.high,
                low=b.low,
                close=b.close,
                volume=b.volume,
            )
            for b in bars
        ]
        self._write_cache(symbol, cached_bars)
        log.info("bar_fetch.cached", symbol=symbol, n=len(cached_bars))
        return cached_bars

    async def fetch_many(
        self,
        symbols: Iterable[str],
        *,
        start: datetime,
        end: datetime,
        timeframe: str = "5Min",
        concurrency: int = 4,
    ) -> dict[str, list[CachedBar]]:
        """Fetch multiple symbols with bounded concurrency (Alpaca rate limit)."""
        sym_list = list(symbols)
        sem = asyncio.Semaphore(concurrency)

        async def _one(sym: str) -> tuple[str, list[CachedBar]]:
            async with sem:
                return sym, await self.fetch(sym, start=start, end=end, timeframe=timeframe)

        results = await asyncio.gather(*(_one(s) for s in sym_list))
        return dict(results)

    # ──────────────────────── cache I/O ────────────────────────

    def _cache_path(self, symbol: str, year_month: str) -> Path:
        d = self.cache_root / symbol.upper()
        d.mkdir(parents=True, exist_ok=True)
        return d / f"{year_month}.parquet"

    def _load_cache(
        self, symbol: str, start: datetime, end: datetime
    ) -> list[CachedBar] | None:
        # Determine the year-month files to read.
        try:
            import pyarrow.parquet as pq  # type: ignore[import-not-found]
        except ImportError:
            return None

        months = self._months_between(start, end)
        rows: list[CachedBar] = []
        for ym in months:
            p = self._cache_path(symbol, ym)
            if not p.exists():
                return None
            try:
                table = pq.read_table(p)
                for row in table.to_pylist():
                    ts = row["ts"]
                    if isinstance(ts, str):
                        ts = datetime.fromisoformat(ts)
                    if ts < start or ts > end:
                        continue
                    rows.append(
                        CachedBar(
                            ts=ts,
                            open=float(row["open"]),
                            high=float(row["high"]),
                            low=float(row["low"]),
                            close=float(row["close"]),
                            volume=float(row["volume"]),
                        )
                    )
            except Exception as e:
                log.warning("bar_fetch.cache_read_err", path=str(p), err=str(e))
                return None
        return rows or None

    def _write_cache(self, symbol: str, bars: list[CachedBar]) -> None:
        if not bars:
            return
        try:
            import pyarrow as pa  # type: ignore[import-not-found]
            import pyarrow.parquet as pq  # type: ignore[import-not-found]
        except ImportError:
            log.debug("bar_fetch.parquet_unavailable")
            return

        # Group bars by (year, month) and write each file.
        groups: dict[str, list[CachedBar]] = {}
        for b in bars:
            ym = b.ts.strftime("%Y-%m")
            groups.setdefault(ym, []).append(b)

        for ym, bs in groups.items():
            p = self._cache_path(symbol, ym)
            existing = self._load_cache_one_file(p)
            merged_by_ts: dict[datetime, CachedBar] = {b.ts: b for b in (existing or [])}
            for b in bs:
                merged_by_ts[b.ts] = b
            sorted_bars = sorted(merged_by_ts.values(), key=lambda b: b.ts)

            table = pa.table(
                {
                    "ts": [b.ts.isoformat() for b in sorted_bars],
                    "open": [b.open for b in sorted_bars],
                    "high": [b.high for b in sorted_bars],
                    "low": [b.low for b in sorted_bars],
                    "close": [b.close for b in sorted_bars],
                    "volume": [b.volume for b in sorted_bars],
                }
            )
            pq.write_table(table, p)

    def _load_cache_one_file(self, p: Path) -> list[CachedBar] | None:
        try:
            import pyarrow.parquet as pq  # type: ignore[import-not-found]
        except ImportError:
            return None
        if not p.exists():
            return None
        try:
            table = pq.read_table(p)
            out: list[CachedBar] = []
            for row in table.to_pylist():
                ts = row["ts"]
                if isinstance(ts, str):
                    ts = datetime.fromisoformat(ts)
                out.append(
                    CachedBar(
                        ts=ts,
                        open=float(row["open"]),
                        high=float(row["high"]),
                        low=float(row["low"]),
                        close=float(row["close"]),
                        volume=float(row["volume"]),
                    )
                )
            return out
        except Exception:
            return None

    @staticmethod
    def _months_between(start: datetime, end: datetime) -> list[str]:
        out: list[str] = []
        cur = start.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        end_marker = end.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        while cur <= end_marker:
            out.append(cur.strftime("%Y-%m"))
            # advance one month
            if cur.month == 12:
                cur = cur.replace(year=cur.year + 1, month=1)
            else:
                cur = cur.replace(month=cur.month + 1)
        return out
