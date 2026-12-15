"""Unit tests for app.ws.broadcaster.Broadcaster (P.72 audit coverage).

The broadcaster is the single fanout point between the engine and every
dashboard WebSocket client, so regressions here are invisible until a live
UI silently stops updating. These tests pin down the load-bearing contracts:

  * add/remove_client are idempotent and never leak queues or writer tasks
  * publish delivers framed JSON (topic/ts/seq/payload) only to subscribers
  * per-topic seq is strictly monotonic and independent across topics
  * backpressure: a full client queue drops the OLDEST frame, keeps the newest
  * a client whose send_text raises is pruned without touching other clients,
    and the writer's self-removal path (remove_client from inside the writer
    task's own finally) must not deadlock on the broadcaster lock
  * unsubscribe (specific topics and all-topics) stops delivery but keeps the
    client registered
  * shutdown cancels every writer task and empties internal state

No app code is touched; the WebSocket side is a local FakeWebSocket that
records send_text calls and can block or fail on demand.
"""
from __future__ import annotations

import asyncio
import json

import pytest

import app.ws.broadcaster as broadcaster_mod
from app.ws.broadcaster import Broadcaster


class FakeWebSocket:
    """Minimal stand-in for starlette WebSocket as seen by Broadcaster.

    Records every frame passed to send_text. Optional behaviors:
      * failing=True  — send_text raises RuntimeError (dead-socket injection)
      * gate=Event    — send_text blocks until the event is set (slow client)
    """

    def __init__(self, *, failing: bool = False, gate: asyncio.Event | None = None):
        self.sent: list[str] = []
        self.send_started = 0
        self._failing = failing
        self._gate = gate

    async def send_text(self, data: str) -> None:
        self.send_started += 1
        if self._failing:
            raise RuntimeError("injected send failure")
        if self._gate is not None:
            await self._gate.wait()
        self.sent.append(data)


async def _until(predicate, timeout: float = 2.0) -> None:
    """Poll `predicate` until true, bounded by wait_for so a broken
    broadcaster fails the test instead of hanging it."""

    async def _poll() -> None:
        while not predicate():
            await asyncio.sleep(0.01)

    await asyncio.wait_for(_poll(), timeout)


def _payloads(ws: FakeWebSocket) -> list[dict]:
    return [json.loads(f) for f in ws.sent]


# ───────────────────────── add / remove ─────────────────────────


@pytest.mark.asyncio
async def test_add_client_is_idempotent():
    bc = Broadcaster()
    ws = FakeWebSocket()
    await bc.add_client(ws)
    queue = bc._client_queues[ws]
    task = bc._writer_tasks[ws]

    await bc.add_client(ws)  # second add must be a no-op

    assert bc._client_queues[ws] is queue
    assert bc._writer_tasks[ws] is task
    assert len(bc._client_queues) == 1
    assert len(bc._writer_tasks) == 1
    await bc.remove_client(ws)


@pytest.mark.asyncio
async def test_remove_client_is_idempotent_and_clears_subscriptions():
    bc = Broadcaster()
    ws = FakeWebSocket()
    await bc.add_client(ws)
    await bc.subscribe(ws, ["orders", "fills"])
    task = bc._writer_tasks[ws]

    await bc.remove_client(ws)

    assert ws not in bc._client_queues
    assert ws not in bc._writer_tasks
    assert bc.client_counts() == {}
    await _until(lambda: task.done())

    # Second remove of an unknown client must be a clean no-op.
    await bc.remove_client(ws)

    # Publishing after removal delivers nothing.
    bc.publish("orders", {"n": 1})
    await asyncio.sleep(0.05)
    assert ws.sent == []


# ───────────────────────── publish / delivery ─────────────────────────


@pytest.mark.asyncio
async def test_publish_delivers_framed_message_to_subscriber():
    bc = Broadcaster()
    ws = FakeWebSocket()
    await bc.add_client(ws)
    await bc.subscribe(ws, ["orders"])

    bc.publish("orders", {"symbol": "AAPL", "qty": 5})
    await _until(lambda: len(ws.sent) == 1)

    frame = _payloads(ws)[0]
    assert frame["topic"] == "orders"
    assert frame["seq"] == 1
    assert frame["payload"] == {"symbol": "AAPL", "qty": 5}
    assert isinstance(frame["ts"], str) and frame["ts"]
    await bc.remove_client(ws)


@pytest.mark.asyncio
async def test_publish_to_unsubscribed_topic_is_noop():
    bc = Broadcaster()
    ws = FakeWebSocket()
    await bc.add_client(ws)
    await bc.subscribe(ws, ["orders"])

    bc.publish("fills", {"n": 1})   # nobody subscribed to fills
    bc.publish("orders", {"n": 2})  # sentinel: proves the pipeline flushed
    await _until(lambda: len(ws.sent) == 1)

    frames = _payloads(ws)
    assert [f["topic"] for f in frames] == ["orders"]
    await bc.remove_client(ws)


@pytest.mark.asyncio
async def test_publish_skips_subscriber_without_registered_queue():
    bc = Broadcaster()
    ghost = FakeWebSocket()
    await bc.subscribe(ghost, ["orders"])  # subscribed but never add_client'ed

    bc.publish("orders", {"n": 1})  # must not raise, must not deliver
    await asyncio.sleep(0.05)
    assert ghost.sent == []

    # A real client added afterwards still gets messages (seq continued).
    real = FakeWebSocket()
    await bc.add_client(real)
    await bc.subscribe(real, ["orders"])
    bc.publish("orders", {"n": 2})
    await _until(lambda: len(real.sent) == 1)
    assert _payloads(real)[0]["seq"] == 2
    await bc.remove_client(real)


@pytest.mark.asyncio
async def test_seq_is_strictly_monotonic_and_per_topic():
    bc = Broadcaster()
    ws = FakeWebSocket()
    await bc.add_client(ws)
    await bc.subscribe(ws, ["alpha", "beta"])

    bc.publish("alpha", {"i": 0})
    bc.publish("beta", {"i": 1})
    bc.publish("alpha", {"i": 2})
    bc.publish("alpha", {"i": 3})
    bc.publish("beta", {"i": 4})
    await _until(lambda: len(ws.sent) == 5)

    frames = _payloads(ws)
    alpha_seqs = [f["seq"] for f in frames if f["topic"] == "alpha"]
    beta_seqs = [f["seq"] for f in frames if f["topic"] == "beta"]
    assert alpha_seqs == [1, 2, 3]
    assert beta_seqs == [1, 2]
    await bc.remove_client(ws)


# ───────────────────────── backpressure ─────────────────────────


@pytest.mark.asyncio
async def test_queue_full_drops_oldest_keeps_newest(monkeypatch):
    # Shrink the per-client cap so the test doesn't push 1000 frames.
    monkeypatch.setattr(broadcaster_mod, "QUEUE_CAP", 3)
    bc = Broadcaster()
    gate = asyncio.Event()
    ws = FakeWebSocket(gate=gate)
    await bc.add_client(ws)
    await bc.subscribe(ws, ["t"])

    # Frame 1: the writer dequeues it and blocks inside send_text,
    # leaving the queue empty and the writer occupied.
    bc.publish("t", {"n": 1})
    await _until(lambda: ws.send_started == 1)

    # Fill the queue to cap while the writer is stuck.
    bc.publish("t", {"n": 2})
    bc.publish("t", {"n": 3})
    bc.publish("t", {"n": 4})
    # Overflow: oldest queued frame (n=2) must be dropped, newest kept.
    bc.publish("t", {"n": 5})

    gate.set()
    await _until(lambda: len(ws.sent) == 4)
    delivered = [f["payload"]["n"] for f in _payloads(ws)]
    assert delivered == [1, 3, 4, 5]
    await bc.remove_client(ws)


# ───────────────────────── failure pruning ─────────────────────────


@pytest.mark.asyncio
async def test_failing_client_pruned_without_breaking_others():
    bc = Broadcaster()
    good = FakeWebSocket()
    bad = FakeWebSocket(failing=True)
    await bc.add_client(good)
    await bc.add_client(bad)
    await bc.subscribe(good, ["orders"])
    await bc.subscribe(bad, ["orders"])
    assert bc.client_counts() == {"orders": 2}

    bc.publish("orders", {"n": 1})
    # Writer for `bad` hits the RuntimeError and prunes it.
    await _until(lambda: bad not in bc._client_queues)
    await _until(lambda: bc.client_counts() == {"orders": 1})

    # The healthy client keeps receiving.
    bc.publish("orders", {"n": 2})
    await _until(lambda: len(good.sent) == 2)
    assert [f["payload"]["n"] for f in _payloads(good)] == [1, 2]
    assert bad.sent == []
    await bc.remove_client(good)


@pytest.mark.asyncio
async def test_writer_self_removal_does_not_deadlock():
    """The writer's finally-block calls remove_client on itself, which
    cancels + awaits its own task while the broadcaster lock cycles.
    Guarded with wait_for: a deadlock here would hold the lock forever."""
    bc = Broadcaster()
    bad = FakeWebSocket(failing=True)
    await bc.add_client(bad)
    await bc.subscribe(bad, ["t"])
    task = bc._writer_tasks[bad]

    bc.publish("t", {"n": 1})

    # The self-removal must complete promptly...
    await asyncio.wait_for(
        _until(lambda: bad not in bc._client_queues and task.done()), timeout=2.0
    )
    # ...and the lock must still be usable afterwards.
    other = FakeWebSocket()
    await asyncio.wait_for(bc.add_client(other), timeout=2.0)
    await asyncio.wait_for(bc.subscribe(other, ["t"]), timeout=2.0)
    # Explicit remove of the already-pruned client is a clean no-op.
    await asyncio.wait_for(bc.remove_client(bad), timeout=2.0)
    await bc.remove_client(other)


# ───────────────────────── unsubscribe ─────────────────────────


@pytest.mark.asyncio
async def test_unsubscribe_specific_topic_stops_only_that_topic():
    bc = Broadcaster()
    ws = FakeWebSocket()
    await bc.add_client(ws)
    await bc.subscribe(ws, ["a", "b"])

    await bc.unsubscribe(ws, ["a"])
    # Unsubscribing a topic that was never subscribed must not raise.
    await bc.unsubscribe(ws, ["never-subscribed"])

    bc.publish("a", {"n": 1})
    bc.publish("b", {"n": 2})
    await _until(lambda: len(ws.sent) == 1)
    assert _payloads(ws)[0]["topic"] == "b"
    await bc.remove_client(ws)


@pytest.mark.asyncio
async def test_unsubscribe_all_keeps_client_registered():
    bc = Broadcaster()
    ws = FakeWebSocket()
    await bc.add_client(ws)
    await bc.subscribe(ws, ["a", "b"])

    await bc.unsubscribe(ws, None)  # drop every topic

    assert bc.client_counts() == {}
    assert ws in bc._client_queues  # still connected, just not listening

    bc.publish("a", {"n": 1})
    bc.publish("b", {"n": 2})
    await asyncio.sleep(0.05)
    assert ws.sent == []

    # Re-subscribing resumes delivery on the same connection.
    await bc.subscribe(ws, ["a"])
    bc.publish("a", {"n": 3})
    await _until(lambda: len(ws.sent) == 1)
    assert _payloads(ws)[0]["payload"]["n"] == 3
    await bc.remove_client(ws)


# ───────────────────────── shutdown / introspection ─────────────────────────


@pytest.mark.asyncio
async def test_shutdown_cancels_all_writers_and_clears_state():
    bc = Broadcaster()
    clients = [FakeWebSocket() for _ in range(3)]
    for ws in clients:
        await bc.add_client(ws)
        await bc.subscribe(ws, ["orders"])
    tasks = list(bc._writer_tasks.values())
    assert len(tasks) == 3

    await asyncio.wait_for(bc.shutdown(), timeout=5.0)

    assert bc._client_queues == {}
    assert bc._writer_tasks == {}
    assert bc.client_counts() == {}
    assert all(t.done() for t in tasks)


@pytest.mark.asyncio
async def test_client_counts_reflects_live_subscriptions():
    bc = Broadcaster()
    ws1 = FakeWebSocket()
    ws2 = FakeWebSocket()
    await bc.add_client(ws1)
    await bc.add_client(ws2)

    assert bc.client_counts() == {}  # no subscriptions yet

    await bc.subscribe(ws1, ["orders", "fills"])
    await bc.subscribe(ws2, ["orders"])
    assert bc.client_counts() == {"orders": 2, "fills": 1}

    await bc.remove_client(ws1)
    assert bc.client_counts() == {"orders": 1}  # empty topics are omitted

    await bc.remove_client(ws2)
    assert bc.client_counts() == {}
