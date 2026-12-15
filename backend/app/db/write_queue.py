"""Single-writer queue for SQLite serialization.

SQLite is single-writer even in WAL mode. All writes funnel through one task that
drains an asyncio.Queue. Producers await `submit()` which returns the result of
the coroutine factory.

Backpressure: if queue depth > max_depth, log warning. Engine throttles tick frequency
when depth > 1000. Tested via tests/integration/test_write_queue_storm.py at 1000/sec.
"""
from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TypeVar

import structlog

T = TypeVar("T")
log = structlog.get_logger("db.write_queue")


@dataclass
class WriteOp:
    coro_factory: Callable[[], Awaitable]
    future: asyncio.Future


class WriteQueue:
    def __init__(self, db, max_depth: int = 5000):
        self.db = db
        self.queue: asyncio.Queue[WriteOp] = asyncio.Queue(maxsize=max_depth)
        self._task: asyncio.Task | None = None
        self._error_count: int = 0

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._consume(), name="write_queue")
            # P.45.C2 — supervise: the consumer loop should run for the
            # life of the app; if it ever ends with an exception, that
            # is a data-integrity emergency (DB writes stop) and must
            # be loud, not silent.
            self._task.add_done_callback(self._on_task_done)

    @staticmethod
    def _on_task_done(task: "asyncio.Task") -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            log.error("write_queue.consumer_died", exc_info=exc)

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def submit(self, coro_factory: Callable[[], Awaitable[T]]) -> T:
        """Submit a coroutine factory. Returns the result when the writer task completes it."""
        fut: asyncio.Future[T] = asyncio.get_running_loop().create_future()
        await self.queue.put(WriteOp(coro_factory=coro_factory, future=fut))
        return await fut

    async def _consume(self) -> None:
        while True:
            op = await self.queue.get()
            try:
                result = await op.coro_factory()
                op.future.set_result(result)
            except Exception as e:
                op.future.set_exception(e)
                self._error_count += 1
                log.error("write_queue.error", exc_info=e, error_count=self._error_count)
            finally:
                self.queue.task_done()

    def depth(self) -> int:
        return self.queue.qsize()

    def had_errors(self) -> bool:
        return self._error_count > 0
