"""P.101 review 10 — the small fixes left after the round-9 review.

- The kill cancels a pending entry by its own id when the entry cannot be read.
- A guard-unreadable audit cancelled mid-write releases its claimed ET day.
- The sleeve rewire (relaunch / soft_restart): review 11 replaced the
  review-10 skip with a hold at 0 (see test_p501_review11_sleeves.py).
- Shutdown also stops the objects a soft_restart rebuilt.
"""

from __future__ import annotations

import asyncio
import math
import pathlib
from datetime import date
from types import SimpleNamespace

import pytest

from app.api.strategies import SLEEVE_LOCKS_KEY
from app.modules.executor.kill_switch import KillSwitch
from app.modules.executor.paper import PaperExecutor


class _EntryBroker:
    def __init__(self, *, cancel_error: Exception | None = None):
        self.cancelled: list[str] = []
        self.cancel_error = cancel_error

    async def get_order(self, oid):
        raise RuntimeError("broker read failed")

    async def cancel_order(self, oid):
        self.cancelled.append(oid)
        if self.cancel_error is not None:
            raise self.cancel_error


def _pending_row():
    return SimpleNamespace(id=7, symbol="AAA", qty=10, alpaca_order_id="ent-7",
                           sm_state="PENDING_FILL", status="OPEN", side="BUY")


@pytest.mark.asyncio
async def test_a_pending_entry_that_cannot_be_read_is_still_cancelled_by_id():
    """review 10 — a failed entry read still cancels the entry by its own id."""
    broker = _EntryBroker()
    ks = KillSwitch(alpaca=broker, mode="LIVE")  # type: ignore[arg-type]
    already: set = set()
    assert await ks._settle_pending_entry(_pending_row(), already) == ("unverified", 0)
    assert broker.cancelled == ["ent-7"]
    assert "ent-7" in already
    # Not cancelled twice in one press.
    assert await ks._settle_pending_entry(_pending_row(), already) == ("unverified", 0)
    assert broker.cancelled == ["ent-7"]


@pytest.mark.asyncio
async def test_a_failed_blind_cancel_still_reports_the_entry_unverified():
    """review 10 — a refused or failed blind cancel changes nothing else."""
    broker = _EntryBroker(cancel_error=RuntimeError("422 not cancelable"))
    ks = KillSwitch(alpaca=broker, mode="LIVE")  # type: ignore[arg-type]
    already: set = set()
    assert await ks._settle_pending_entry(_pending_row(), already) == ("unverified", 0)
    assert broker.cancelled == ["ent-7"]
    assert "ent-7" not in already


class _AuditStub:
    def __init__(self, behaviour):
        self._d = None
        self.calls = 0
        self.behaviour = behaviour

    def _et_today(self):
        return date(2026, 9, 18)

    async def _audit(self, action, payload):
        self.calls += 1
        return await self.behaviour()


@pytest.mark.asyncio
async def test_a_cancelled_guard_audit_releases_the_claimed_day():
    """review 10 — a refusal cancelled mid-write leaves the day unclaimed."""
    async def cancelled():
        raise asyncio.CancelledError()

    stub = _AuditStub(cancelled)
    with pytest.raises(asyncio.CancelledError):
        await PaperExecutor._audit_guards_unread(stub, "_d", "CLOSE_GUARDS_UNREADABLE", {})
    assert stub._d is None

    async def ok():
        return True

    stub.behaviour = ok
    await PaperExecutor._audit_guards_unread(stub, "_d", "CLOSE_GUARDS_UNREADABLE", {})
    await PaperExecutor._audit_guards_unread(stub, "_d", "CLOSE_GUARDS_UNREADABLE", {})
    assert stub._d == "2026-09-18"
    assert stub.calls == 2  # the cancelled attempt, then one successful write


class _ES:
    def __init__(self, **d):
        self.store = dict(d)

    async def get(self, k):
        return self.store.get(k)

    async def set(self, k, v):
        self.store[k] = v


def _strat(running: float):
    cls = type("Design8", (), {"sleeve_pct": 0.08})
    s = cls()
    s.sleeve_pct = running
    return s


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [math.nan, -0.5, math.inf, True, "garbage"])
async def test_the_rewire_holds_an_unusable_saved_lock_at_zero(bad):
    """review 11 — a rebuilt strategy starts at its design sleeve; an
    unusable saved lock now holds it at 0 (review 10 skipped it, which
    ran a strategy a negative lock had held at 0 at full design)."""
    from app.api.settings import _rewire_sleeve_locks

    a = _strat(0.08)
    locked: list = []
    sleeve = SimpleNamespace(lock=lambda sid, pct: locked.append((sid, pct)))
    es = _ES(**{SLEEVE_LOCKS_KEY: {"A": bad}})
    orch = SimpleNamespace(slots={"A": SimpleNamespace(strategy=a)})
    await _rewire_sleeve_locks(
        SimpleNamespace(_prior_sleeve_locks=None, engine_state_repo=es), sleeve, orch
    )
    assert a.sleeve_pct == 0.0
    assert locked == [("A", 0.0)]


@pytest.mark.asyncio
async def test_the_rewire_still_applies_a_usable_saved_lock():
    """review 10 control — a valid saved lock is re-applied as before."""
    from app.api.settings import _rewire_sleeve_locks

    a = _strat(0.08)
    sleeve = SimpleNamespace(lock=lambda sid, pct: None)
    es = _ES(**{SLEEVE_LOCKS_KEY: {"A": 0.03}})
    orch = SimpleNamespace(slots={"A": SimpleNamespace(strategy=a)})
    await _rewire_sleeve_locks(
        SimpleNamespace(_prior_sleeve_locks=None, engine_state_repo=es), sleeve, orch
    )
    assert a.sleeve_pct == pytest.approx(0.03)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("target", "expected"),
    [(-0.3, 0.0), ("garbage", 0.0), (math.nan, 0.0), (True, 0.0), (0.02, 0.02)],
)
async def test_the_rewire_holds_an_unusable_reallocator_target_at_zero(target, expected):
    """review 11 — an unusable saved reallocator cut holds the rebuilt
    strategy at 0 until the weekly pass rewrites it; a usable one applies."""
    from app.api.settings import _rewire_sleeve_locks

    d = _strat(0.08)
    es = _ES(sleeve_realloc_applied={"targets": {"D": target}})
    orch = SimpleNamespace(slots={"D": SimpleNamespace(strategy=d)})
    await _rewire_sleeve_locks(
        SimpleNamespace(_prior_sleeve_locks=None, engine_state_repo=es),
        SimpleNamespace(lock=lambda sid, pct: None),
        orch,
    )
    assert d.sleeve_pct == pytest.approx(expected)


def test_shutdown_also_stops_the_objects_a_soft_restart_rebuilt():
    """review 10 — the rebuilt reconciler's stop() (its last id save) runs at
    exit; review 11 — before the boot object's."""
    src = (pathlib.Path(__file__).resolve().parents[2] / "app" / "lifespan.py").read_text(
        encoding="utf-8"
    )
    block = src[src.index('("orchestrator", orchestrator),'):]
    block = block[: block.index("adaptive.persist()")]
    for name in ('("reconciler", reconciler)', '("market_data", market_data)'):
        assert name in block
    assert "getattr(app.state, _name, None)" in block
    assert "await _obj.stop()" in block
    assert "(_running, *reversed(_retired), _boot)" in block
