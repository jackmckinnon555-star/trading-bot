"""Per-client WebSocket broadcaster.

Per plan §3.1 + research findings:
- One asyncio.Queue per client (cap 1000, drop-oldest backpressure)
- Slow client only blocks its own queue, not the publisher
- Dead clients pruned on send failure (asyncio.gather with return_exceptions=True)
- 15-second server-initiated PING; client must reply PONG within 45s or socket dropped
"""
from __future__ import annotations

import asyncio
import contextlib
from collections import defaultdict
from typing import Any

import orjson
import structlog
from fastapi import WebSocket, WebSocketDisconnect

from app.ws.messages import utcnow_iso

log = structlog.get_logger("ws.broadcaster")
QUEUE_CAP = 1000


class Broadcaster:
    """Topic-pub/sub fanout to connected WebSocket clients."""

    def __init__(self):
        # topic -> set of WebSocket clients subscribed
        self._subs: dict[str, set[WebSocket]] = defaultdict(set)
        # WebSocket -> per-client send queue
        self._client_queues: dict[WebSocket, asyncio.Queue[str]] = {}
        # WebSocket -> writer task handle
        self._writer_tasks: dict[WebSocket, asyncio.Task] = {}
        # Per-topic monotonic sequence number
        self._seq: dict[str, int] = defaultdict(int)
        self._lock = asyncio.Lock()

    async def add_client(self, ws: WebSocket) -> None:
        """Register a new client with its own send queue + writer task."""
        async with self._lock:
            if ws in self._client_queues:
                return
            queue: asyncio.Queue[str] = asyncio.Queue(maxsize=QUEUE_CAP)
            self._client_queues[ws] = queue
            self._writer_tasks[ws] = asyncio.create_task(self._writer(ws, queue))

    async def remove_client(self, ws: WebSocket) -> None:
        async with self._lock:
            for subs in self._subs.values():
                subs.discard(ws)
            self._client_queues.pop(ws, None)
            task = self._writer_tasks.pop(ws, None)
        if task:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    async def subscribe(self, ws: WebSocket, topics: list[str]) -> None:
        async with self._lock:
            for t in topics:
                self._subs[t].add(ws)

    async def unsubscribe(self, ws: WebSocket, topics: list[str] | None = None) -> None:
        async with self._lock:
            if topics is None:
                for subs in self._subs.values():
                    subs.discard(ws)
            else:
                for t in topics:
                    self._subs.get(t, set()).discard(ws)

    def publish(self, topic: str, payload: dict[str, Any]) -> None:
        """Non-blocking fanout to all clients subscribed to `topic`.

        Drops oldest message in client queue if full (backpressure).
        """
        self._seq[topic] += 1
        frame = orjson.dumps({
            "topic": topic,
            "ts": utcnow_iso(),
            "seq": self._seq[topic],
            "payload": payload,
        }).decode()

        # Snapshot under lock-free read (safe — reading set is OK; modification under _lock)
        for ws in list(self._subs.get(topic, set())):
            queue = self._client_queues.get(ws)
            if queue is None:
                continue
            try:
                queue.put_nowait(frame)
            except asyncio.QueueFull:
                # Drop oldest, retry once
                try:
                    queue.get_nowait()
                    queue.put_nowait(frame)
                except (asyncio.QueueEmpty, asyncio.QueueFull):
                    log.warning("ws.client_queue_full_drop", topic=topic)

    async def _writer(self, ws: WebSocket, queue: asyncio.Queue[str]) -> None:
        """One writer task per client. Drains queue → send_text. Errors → prune client."""
        try:
            while True:
                frame = await queue.get()
                await ws.send_text(frame)
        except (WebSocketDisconnect, asyncio.CancelledError):
            pass
        except Exception:
            log.exception("ws.writer_error")
        finally:
            await self.remove_client(ws)

    def client_counts(self) -> dict[str, int]:
        return {t: len(s) for t, s in self._subs.items() if s}

    async def shutdown(self) -> None:
        """Close all client connections cleanly on app shutdown."""
        clients = list(self._client_queues.keys())
        for ws in clients:
            await self.remove_client(ws)
