"""Event router — fan-in for EDGAR + Finnhub news into a single async queue.

Per pivot plan §P.C.S1. Two background tasks (one per source) drain into
a shared `asyncio.Queue[Event]` capped at 1024 entries with drop-oldest
backpressure. Per-source dedupe (5000-entry LRU set) prevents the same
filing or article from being emitted twice across overlapping polls.

`LlmEventStrategy` (P.C session 2) consumes via the `events()` async
iterator. The router exposes `start()` / `stop()` for lifecycle and
`health()` for the dashboard.

Source-crash isolation: a failure in one task is logged + the task is
restarted after a 10s cool-down. The other source keeps running.
"""
from __future__ import annotations

import asyncio
import collections
import contextlib
from collections import OrderedDict
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog

from app.modules.market_data.events import Event, event_dedupe_key

log = structlog.get_logger("md.event_router")


@dataclass(slots=True)
class _LruSet:
    """Bounded ordered set — add/contains O(1)."""
    cap: int
    _items: OrderedDict[str, None] = field(default_factory=OrderedDict)

    def __contains__(self, key: str) -> bool:
        return key in self._items

    def add(self, key: str) -> None:
        if key in self._items:
            self._items.move_to_end(key)
            return
        self._items[key] = None
        if len(self._items) > self.cap:
            self._items.popitem(last=False)


@dataclass(slots=True)
class _SourceState:
    name: str
    enabled: bool
    seen: _LruSet
    last_run_at: datetime | None = None
    last_error: str | None = None
    error_count: int = 0
    emitted_count: int = 0


class EventRouter:
    def __init__(
        self,
        *,
        edgar=None,                 # EdgarClient | None
        finnhub=None,               # FinnhubClient | None
        watchlist: list[str] | None = None,
        max_queue: int = 1024,
        edgar_poll_seconds: int = 60,
        news_poll_seconds: int = 90,
        news_lookback_seconds: int = 600,
        dedupe_lru_size: int = 5000,
        cool_down_seconds: int = 10,
        recent_size: int = 200,
    ) -> None:
        self.edgar = edgar
        self.finnhub = finnhub
        self.watchlist = list(watchlist or [])
        self.max_queue = max_queue
        self.edgar_poll_seconds = edgar_poll_seconds
        self.news_poll_seconds = news_poll_seconds
        self.news_lookback_seconds = news_lookback_seconds
        self.cool_down_seconds = cool_down_seconds

        self._queue: asyncio.Queue[Event] = asyncio.Queue(maxsize=max_queue)
        # P.101 C11 — a bounded READ-ONLY copy of recent emits for the
        # dashboard's news feed. `/api/events/recent` probed for methods this
        # class never had, so the feed was always empty; reading the queue
        # instead would steal events from the strategies that consume it.
        self._recent: collections.deque[Event] = collections.deque(maxlen=recent_size)
        self._stop = asyncio.Event()
        self._tasks: list[asyncio.Task] = []
        # P.101 review 19 — per-source task (so a dead one can be respawned)
        # and an optional heartbeat repo (lifespan assigns it).
        self._task_by_source: dict[str, asyncio.Task] = {}
        self.heartbeat_repo = None
        # P.101 review 20 (LOOPS19-10 / SD2) — a poll that returns normally
        # can still have failed (EDGAR answers a 4xx with [] and backs off;
        # a news fetch fails per symbol). The poll leaves the reason here for
        # the wrapper's beat.
        self._cycle_error: dict[str, str] = {}
        self._sources: dict[str, _SourceState] = {
            "edgar": _SourceState(
                "edgar",
                enabled=edgar is not None,
                seen=_LruSet(cap=dedupe_lru_size),
            ),
            "finnhub_news": _SourceState(
                "finnhub_news",
                enabled=finnhub is not None,
                seen=_LruSet(cap=dedupe_lru_size),
            ),
        }
        self._started = False

    # ─────────────────────── lifecycle ───────────────────────

    def _source_fn(self, name: str):
        return {
            "edgar": self._poll_edgar,
            "finnhub_news": self._poll_finnhub_news,
        }[name]

    def _spawn(self, name: str) -> None:
        t = asyncio.create_task(
            self._run_source(self._source_fn(name), name),
            name=f"event_router.{name}",
        )
        self._tasks = [x for x in self._tasks if not x.done()]
        self._tasks.append(t)
        self._task_by_source[name] = t

    def dead_sources(self) -> list[str]:
        """P.101 review 19 — enabled sources whose task ended while the
        router is started (a BaseException leaking from an HTTP client ends
        `_run_source`; nothing noticed)."""
        if not self._started:
            return []
        out = []
        for name, s in self._sources.items():
            if not s.enabled:
                continue
            t = self._task_by_source.get(name)
            if t is None or t.done():
                out.append(name)
        return out

    async def start(self) -> None:
        if self._started:
            # P.101 review 19 — a 'restart' (soft_restart calls start()
            # again) respawns any source whose task ended instead of
            # returning with the source dead until a relaunch.
            for name in self.dead_sources():
                log.warning("event_router.source_respawned", source=name)
                self._spawn(name)
            return
        self._stop.clear()
        for name in ("edgar", "finnhub_news"):
            if self._sources[name].enabled:
                self._spawn(name)
        self._started = True
        log.info(
            "event_router.started",
            sources=[
                name for name, s in self._sources.items() if s.enabled
            ],
            max_queue=self.max_queue,
        )

    async def stop(self) -> None:
        self._stop.set()
        for t in self._tasks:
            t.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        self._tasks.clear()
        self._task_by_source.clear()
        self._started = False
        log.info("event_router.stopped")

    @property
    def started(self) -> bool:
        return self._started

    def queue_size(self) -> int:
        return self._queue.qsize()

    def recent(self, limit: int = 20) -> list[Event]:
        """Newest-first copy of recently emitted events. Never touches the
        strategy queue."""
        n = max(0, int(limit))
        return list(reversed(self._recent))[:n]

    # ─────────────────────── consumer ───────────────────────

    async def events(self) -> AsyncIterator[Event]:
        """Async iterator yielding Events as they arrive.

        Suspends on an empty queue. The orchestrator's strategy ticks
        consume via `await asyncio.wait_for(it.__anext__(), timeout=...)`
        when integrating per-tick polling.
        """
        while not self._stop.is_set():
            ev = await self._queue.get()
            yield ev

    async def drain_available(self, max_items: int = 64) -> list[Event]:
        """Non-blocking pull of all currently-enqueued events, up to
        `max_items`. Strategies use this in INTRADAY mode to consume
        whatever's pending without blocking the tick loop."""
        out: list[Event] = []
        for _ in range(max_items):
            try:
                out.append(self._queue.get_nowait())
            except asyncio.QueueEmpty:
                break
        return out

    # ─────────────────────── direct enqueue (testable) ───────────────────────

    async def _enqueue(self, ev: Event, *, source: str) -> bool:
        """Enqueue with dedupe + drop-oldest backpressure.

        Returns True on emit, False on dedupe or invalid source.
        """
        state = self._sources.get(source)
        if state is None:
            return False
        key = event_dedupe_key(ev)
        if key in state.seen:
            return False
        state.seen.add(key)

        # Drop-oldest backpressure.
        if self._queue.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                _ = self._queue.get_nowait()
        await self._queue.put(ev)
        self._recent.append(ev)
        state.emitted_count += 1
        return True

    # ─────────────────────── source loops ───────────────────────

    async def _run_source(
        self, fn, source_name: str
    ) -> None:
        """Wrap a source poll function with crash-isolation + cool-down."""
        state = self._sources[source_name]
        interval = (
            self.edgar_poll_seconds
            if source_name == "edgar"
            else self.news_poll_seconds
        )
        while not self._stop.is_set():
            try:
                self._cycle_error.pop(source_name, None)
                idle = await fn()
                soft_err = self._cycle_error.pop(source_name, None)
                state.last_run_at = datetime.now(UTC)
                state.last_error = soft_err
                await self._beat(
                    source_name, self._beat_interval(source_name, interval), soft_err
                )
                if idle is True:
                    # P.101 review 19 — nothing to poll (no client, an empty
                    # watchlist): the poll returned without awaiting, and this
                    # loop then spun the event loop. Wait one interval.
                    await self._idle_wait(interval)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                state.error_count += 1
                state.last_error = str(e)
                log.warning(
                    "event_router.source_err",
                    source=source_name,
                    err=str(e),
                )
                await self._beat(source_name, interval, str(e) or type(e).__name__)
                # Cool-down before retry so we don't hot-loop on a bug.
                try:
                    await asyncio.wait_for(
                        self._stop.wait(),
                        timeout=self.cool_down_seconds,
                    )
                    return
                except TimeoutError:
                    pass

    async def _beat(
        self, source_name: str, interval: int, err: str | None
    ) -> None:
        """P.101 review 19 — per-source liveness with its last error."""
        hb = self.heartbeat_repo
        if hb is None:
            return
        with contextlib.suppress(Exception):
            await hb.bump(
                f"event_router.{source_name}",
                expected_interval_s=int(max(60, interval)),
                last_error=err,
            )

    def _beat_interval(self, source_name: str, interval: float) -> float:
        """P.101 review 20 (LOOPS19-10) — the cadence the next beat will
        really keep. EDGAR's back-off (up to 5 min after repeated 4xx) delays
        the next poll, and a row registered at 60 s read dead most of the
        time while the source was running and backing off."""
        if source_name == "edgar" and self.edgar is not None:
            try:
                return max(
                    float(interval),
                    float(getattr(self.edgar, "last_backoff_s", 0.0) or 0.0),
                )
            except Exception:  # noqa: BLE001
                return float(interval)
        return float(interval)

    async def _idle_wait(self, seconds: float) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._stop.wait(), timeout=seconds)

    async def _poll_edgar(self) -> bool | None:
        if self.edgar is None:
            # P.101 review 19 — True = idle: the wrapper waits an interval
            # (an await-free return in its loop spun the event loop).
            return True
        # Each iteration polls then sleeps. The loop wrapper restarts
        # this on exception, so we DO NOT loop forever inside here.
        since = datetime.now(UTC) - timedelta(
            seconds=self.edgar_poll_seconds * 2
        )
        filings = await self.edgar.poll_8k(since=since)
        _err = getattr(self.edgar, "last_error", None)
        if _err:
            self._cycle_error["edgar"] = str(_err)
        for f in filings:
            await self._enqueue(f, source="edgar")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(
                self._stop.wait(), timeout=self.edgar_poll_seconds
            )

    async def _poll_finnhub_news(self) -> bool | None:
        if self.finnhub is None or not self.watchlist:
            # P.101 review 19 — True = idle: the wrapper waits an interval
            # (an empty watchlist returned without awaiting inside the
            # wrapper's `while` loop and spun the event loop).
            return True
        since = datetime.now(UTC) - timedelta(
            seconds=self.news_lookback_seconds
        )
        failed: list[str] = []
        first_err: str | None = None
        for symbol in self.watchlist:
            # P.101 review 20 (SD2) — the real client never raises (it logs
            # and returns []), so its own `last_error` is the failure signal;
            # the except below stays for clients that do raise.
            with contextlib.suppress(Exception):
                self.finnhub.last_error = None
            try:
                events = await self.finnhub.get_company_news(symbol, since=since)
            except Exception as e:
                log.warning(
                    "event_router.finnhub_per_symbol_err",
                    symbol=symbol,
                    err=str(e),
                )
                failed.append(symbol)
                if first_err is None:
                    first_err = f"{type(e).__name__}: {e}"[:160]
                continue
            _ferr = getattr(self.finnhub, "last_error", None)
            if _ferr:
                failed.append(symbol)
                if first_err is None:
                    first_err = str(_ferr)[:160]
            for ev in events:
                await self._enqueue(ev, source="finnhub_news")
        if failed:
            # P.101 review 20 (SD2) — every per-symbol failure was only
            # logged, so a revoked or rate-limited key read as a healthy
            # source with no error.
            self._cycle_error["finnhub_news"] = (
                f"news fetch failed for {len(failed)} of "
                f"{len(self.watchlist)} symbols: {first_err}"
            )
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(
                self._stop.wait(), timeout=self.news_poll_seconds
            )

    # ─────────────────────── health ───────────────────────

    def health(self) -> dict[str, Any]:
        dead = self.dead_sources()
        return {
            "started": self._started,
            # P.101 review 19 — sources whose task ended while started.
            "dead_sources": dead,
            "queue_size": self._queue.qsize(),
            "queue_max": self.max_queue,
            "watchlist": list(self.watchlist),
            "sources": {
                name: {
                    "enabled": s.enabled,
                    "last_run_at": (
                        s.last_run_at.isoformat() if s.last_run_at else None
                    ),
                    "last_error": s.last_error,
                    "error_count": s.error_count,
                    "emitted_count": s.emitted_count,
                    "task_alive": s.enabled and name not in dead,
                }
                for name, s in self._sources.items()
            },
        }
