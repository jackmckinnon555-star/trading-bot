"""P.91 — tiny LiveTradingLock stand-ins for executor unit tests.

`PaperExecutor.submit` consults `live_lock.report_cached()` on EVERY LIVE
submit and fails CLOSED when the lock is missing or raises. Tests that
exercise a LIVE submit for some OTHER reason (ceilings, child-leg
registration, source tagging) inject `OpenLiveLock()` so the gate passes;
tests of the gate itself use `ClosedLiveLock([...])` / `RaisingLiveLock()`.
"""
from __future__ import annotations

from types import SimpleNamespace


class _Report:
    def __init__(self, blockers: list[str]):
        self._blockers = list(blockers)
        self.unlocked = not self._blockers
        self.failed = list(self._blockers)
        self.details = {}
        self.gates = [
            SimpleNamespace(key=b, label=b, passing=False, hint="",
                            required_for_connect=True, detail=None)
            for b in self._blockers
        ]

    def order_blockers(self) -> list[str]:
        return list(self._blockers)

    def connect_blockers(self) -> list[str]:
        return list(self._blockers)

    @property
    def connect_ready(self) -> bool:
        return not self._blockers

    @property
    def orders_ready(self) -> bool:
        return not self._blockers


class OpenLiveLock:
    """Every gate passing."""

    def __init__(self):
        self.calls = 0

    async def report_cached(self):
        self.calls += 1
        return _Report([])

    async def is_unlocked(self):
        return await self.report_cached()

    def invalidate(self) -> None:
        pass


class ClosedLiveLock:
    """One or more gates failing (labels given)."""

    def __init__(self, blockers: list[str] | None = None):
        self.blockers = list(blockers or ["Armed for today"])
        self.calls = 0

    async def report_cached(self):
        self.calls += 1
        return _Report(self.blockers)

    async def is_unlocked(self):
        return await self.report_cached()

    def invalidate(self) -> None:
        pass


class RaisingLiveLock:
    """Evaluation blows up — the executor must FAIL CLOSED."""

    async def report_cached(self):
        raise RuntimeError("lock exploded")

    async def is_unlocked(self):
        raise RuntimeError("lock exploded")

    def invalidate(self) -> None:
        pass
