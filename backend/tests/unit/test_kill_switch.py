"""P.46.B.5 — Unit tests for the KillSwitch.

Covers:
  - First engagement: cancel orders + close positions + set killed + persist
  - Idempotent re-engage when already killed
  - Retry path when positions remain after first close
  - Broadcaster fires HEALTH event with the right shape
  - Exception in cancel_all does not abort the close path
"""
from __future__ import annotations

import pytest

from app.modules.executor.kill_switch import KillSwitch


class _FakeAlpaca:
    """Captures broker mutations + lets tests inject failure modes."""

    def __init__(
        self,
        *,
        positions_after_close=None,
        cancel_raises=False,
        close_raises=False,
    ):
        self.cancel_calls = 0
        self.close_calls = 0
        self.list_calls = 0
        self._cancel_raises = cancel_raises
        self._close_raises = close_raises
        # Each call to list_positions pops the next snapshot. By default
        # empties on first list (positions cleanly closed).
        self._positions_iter = iter(positions_after_close or [[]])

    async def cancel_all_orders(self) -> int:
        self.cancel_calls += 1
        if self._cancel_raises:
            raise RuntimeError("broker error: cancel_all")
        return 3  # pretend 3 orders existed

    async def close_all_positions(self, *, cancel_orders: bool = True):
        self.close_calls += 1
        if self._close_raises:
            raise RuntimeError("broker error: close_all")
        # 2 positions closed per call.
        return [
            {"symbol": "AAPL", "qty": 100},
            {"symbol": "MSFT", "qty": 50},
        ]

    async def list_positions(self):
        self.list_calls += 1
        try:
            return next(self._positions_iter)
        except StopIteration:
            return []


class _FakeStateRepo:
    def __init__(self):
        self.store: dict = {}

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value):
        self.store[key] = value


class _FakeBroadcaster:
    def __init__(self):
        self.published: list[tuple[str, dict]] = []

    def publish(self, topic: str, payload: dict) -> None:
        self.published.append((topic, payload))


# ─────────────────────────── first engage ───────────────────────────


@pytest.mark.asyncio
async def test_engage_cancels_orders_and_closes_positions():
    alp = _FakeAlpaca(positions_after_close=[[]])  # cleanly empty
    state = _FakeStateRepo()
    bc = _FakeBroadcaster()
    ks = KillSwitch(
        alpaca=alp, engine_state_repo=state, broadcaster=bc
    )

    result = await ks.engage(reason="DAILY_LOSS_5PCT")

    assert alp.cancel_calls == 1
    assert alp.close_calls == 1
    assert ks.killed is True
    # Persisted to engine_state with the reason.
    persisted = state.store.get("kill_paused")
    assert isinstance(persisted, dict)
    assert persisted["killed"] is True
    assert persisted["reason"] == "DAILY_LOSS_5PCT"
    # Result shape from the kill switch.
    assert result["orders_canceled"] == 3
    assert result["positions_closed"] == 2
    assert result["retries"] == 0


@pytest.mark.asyncio
async def test_engage_is_idempotent():
    alp = _FakeAlpaca(positions_after_close=[[]])
    ks = KillSwitch(alpaca=alp)
    await ks.engage(reason="first")
    assert ks.killed is True
    # Second call: must not retry the broker.
    result = await ks.engage(reason="second")
    # P.91 Batch 5 review — the shape gained `own_rows` so a caller can tell
    # "nothing to flatten" apart from "had positions, closed none"; the
    # already-engaged path reports 0 for everything.
    # P.91 Batch 7 — a re-press now carries `already_engaged` so the
    # endpoint cannot upgrade its zeros into a clean "complete" verdict.
    assert result["already_engaged"] is True
    assert result == {
        "already_engaged": True,
        "orders_canceled": 0,
        "positions_closed": 0,
        "retries": 0,
        "own_rows": 0,
    }
    assert alp.cancel_calls == 1  # not incremented


# ─────────────────────────── retry path ───────────────────────────


@pytest.mark.asyncio
async def test_engage_retries_when_positions_remain():
    """If list_positions still returns rows after the first close,
    KillSwitch retries once. The retry must increment `closed` count."""
    # First list_positions call returns 1 stuck position; second returns []
    stuck = [{"symbol": "TSLA", "qty": 10}]
    alp = _FakeAlpaca(positions_after_close=[stuck, []])
    ks = KillSwitch(alpaca=alp)

    result = await ks.engage(reason="retry_test")

    assert ks.killed is True
    assert alp.close_calls == 2  # initial + retry
    assert result["retries"] == 1


# ─────────────────────────── failure modes ───────────────────────────


@pytest.mark.asyncio
async def test_cancel_failure_does_not_abort_close():
    """If cancel_all raises, KillSwitch should still try to close
    positions — orders being un-cancellable is a soft failure."""
    alp = _FakeAlpaca(cancel_raises=True, positions_after_close=[[]])
    ks = KillSwitch(alpaca=alp)
    await ks.engage(reason="cancel_fail")
    # cancel raised, but close still ran.
    assert alp.cancel_calls == 1
    assert alp.close_calls == 1
    assert ks.killed is True


@pytest.mark.asyncio
async def test_close_failure_still_sets_killed():
    """Even if close_all raises, KillSwitch sets killed=True so the
    operator-visible state matches intent (operator clicked KILL)."""
    alp = _FakeAlpaca(close_raises=True, positions_after_close=[[]])
    ks = KillSwitch(alpaca=alp)
    await ks.engage(reason="close_fail")
    assert ks.killed is True


# ─────────────────────────── broadcast shape ───────────────────────────


@pytest.mark.asyncio
async def test_engage_broadcasts_health_event():
    alp = _FakeAlpaca(positions_after_close=[[]])
    bc = _FakeBroadcaster()
    ks = KillSwitch(alpaca=alp, broadcaster=bc)
    await ks.engage(reason="broadcast_test")

    health_events = [p for (t, p) in bc.published if t == "HEALTH"]
    assert health_events, "no HEALTH broadcast from engage"
    # Find the kill-switch event.
    kill_events = [
        e for e in health_events if e.get("event") == "KILL_SWITCH"
    ]
    assert kill_events, "HEALTH/KILL_SWITCH event missing"
    assert kill_events[0]["reason"] == "broadcast_test"
    assert kill_events[0]["orders_canceled"] == 3
    assert kill_events[0]["positions_closed"] == 2
