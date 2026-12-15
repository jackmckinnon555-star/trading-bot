"""P.77.0 — orchestrator last-known-equity fallback for the sizing cache.

A persistent broker account-read failure from boot used to leave
`_cached_equity` at its 0.0 initial value, zeroing fraction-of-equity
sizing and silently stalling every strategy. With an `equity_curve_repo`
wired (DEMO/PAPER only — build_orchestrator nulls it in LIVE), the cache
now fills the void from the most recent persisted account-equity snapshot.
The fallback ONLY fills the void; it never overrides a real cached value.
"""
from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.modules.strategies.orchestrator import StrategyOrchestrator


class _RaisingBroker:
    async def get_account(self):
        raise RuntimeError("broker down")


class _FakeEquityRepo:
    def __init__(self, value=91234.5):
        self.value = value
        self.calls = 0

    async def latest_account_equity(self):
        self.calls += 1
        if self.value is None:
            return None
        return (self.value, datetime.now(UTC))


def _orch(*, repo=None, broker=None) -> StrategyOrchestrator:
    return StrategyOrchestrator(
        market_data=None,
        sizer=None,
        executor=SimpleNamespace(alpaca=broker or _RaisingBroker()),
        kill_switch=None,
        equity_curve_repo=repo,
    )


@pytest.mark.asyncio
async def test_fallback_fills_the_void_when_broker_fails():
    repo = _FakeEquityRepo(91234.5)
    orch = _orch(repo=repo)
    assert orch._cached_equity == 0.0
    await orch._refresh_account_cache()
    assert orch._cached_equity == 91234.5
    assert repo.calls == 1
    # The rolling history feeds the SmartSizer drawdown haircut — it must
    # receive the fallback value too.
    assert list(orch._equity_history)[-1] == 91234.5


@pytest.mark.asyncio
async def test_fallback_never_overrides_a_real_cached_value():
    repo = _FakeEquityRepo(50.0)
    orch = _orch(repo=repo)
    orch._cached_equity = 100_000.0  # a real prior read
    await orch._refresh_account_cache()
    # Broker failed, but the cache already holds a real value → untouched.
    assert orch._cached_equity == 100_000.0
    assert repo.calls == 0


@pytest.mark.asyncio
async def test_no_repo_keeps_the_old_behavior():
    """LIVE wiring (build_orchestrator passes repo=None) → cache stays 0."""
    orch = _orch(repo=None)
    await orch._refresh_account_cache()
    assert orch._cached_equity == 0.0


@pytest.mark.asyncio
async def test_repo_with_no_snapshot_keeps_zero():
    orch = _orch(repo=_FakeEquityRepo(value=None))
    await orch._refresh_account_cache()
    assert orch._cached_equity == 0.0


@pytest.mark.asyncio
async def test_successful_broker_read_ignores_fallback():
    class _OkBroker:
        async def get_account(self):
            return SimpleNamespace(equity=77777.0)

    repo = _FakeEquityRepo(1.0)
    orch = _orch(repo=repo, broker=_OkBroker())
    await orch._refresh_account_cache()
    assert orch._cached_equity == 77777.0
    assert repo.calls == 0


def test_build_orchestrator_nulls_repo_in_live():
    """The LIVE fail-safe is enforced at the factory: repo never reaches
    the orchestrator when mode is LIVE."""
    from app.modules.strategies.registry import build_orchestrator

    repo = _FakeEquityRepo()
    for mode, expect in (("PAPER", repo), ("DEMO", repo), ("LIVE", None)):
        settings = SimpleNamespace(mode=mode, tick_period_seconds=5.0)
        orch = build_orchestrator(
            settings=settings,
            market_data=None,
            sizer=None,
            executor=None,
            kill_switch=None,
            equity_curve_repo=repo,
        )
        assert orch.equity_curve_repo is expect, mode
