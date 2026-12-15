"""P.50.B2 — /api/health/summary reads the 60s audit cache.

The badge polls the summary every 5s; before P.50 each poll scanned 500
audit rows + ran a unified-trades query (~144k row-scans/day). Now
lifespan's `_audit_cache_loop` pre-computes the counters into app.state
and the handler must NOT touch the repos when the cache is ready.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.api.health import health_summary


def _request(state) -> SimpleNamespace:
    return SimpleNamespace(app=SimpleNamespace(state=state))


@pytest.mark.asyncio
async def test_cached_path_does_not_hit_repos():
    audit_repo = SimpleNamespace(recent=AsyncMock())
    trades_repo = SimpleNamespace(list_recent_unified=AsyncMock())
    state = SimpleNamespace(
        audit_cache_ready=True,
        audit_errors_1h_cached=3,
        audit_warnings_1h_cached=7,
        last_trade_entry_ts_cached=datetime.now(UTC) - timedelta(seconds=90),
        audit_repo=audit_repo,
        trades_repo=trades_repo,
    )
    body = await health_summary(_request(state))
    assert body["errors_1h"] == 3
    assert body["warnings_1h"] == 7
    # Age computed at request time from the cached ts (~90s).
    assert 80 <= body["last_trade_ago_s"] <= 100
    # The whole point: no per-poll repo scans.
    audit_repo.recent.assert_not_awaited()
    trades_repo.list_recent_unified.assert_not_awaited()


@pytest.mark.asyncio
async def test_fallback_path_used_before_cache_ready():
    """First ≤60s after boot (cache not ready) → inline scan still
    works and produces the counters."""
    now = datetime.now(UTC)

    class _Row:
        def __init__(self, action, ts):
            self.action = action
            self.ts = ts

    audit_repo = SimpleNamespace(
        recent=AsyncMock(return_value=[
            _Row("STRATEGY_TRADE_FAILED", now.replace(tzinfo=None)),
            _Row("STRATEGY_TRADE_SUBMITTED", now.replace(tzinfo=None)),
        ])
    )
    trades_repo = SimpleNamespace(
        list_recent_unified=AsyncMock(return_value=[])
    )
    state = SimpleNamespace(
        audit_repo=audit_repo,
        trades_repo=trades_repo,
        # audit_cache_ready intentionally ABSENT → falsy via getattr.
    )
    body = await health_summary(_request(state))
    audit_repo.recent.assert_awaited()
    assert body["errors_1h"] >= 1


@pytest.mark.asyncio
async def test_cached_none_trade_ts_yields_null_age():
    state = SimpleNamespace(
        audit_cache_ready=True,
        audit_errors_1h_cached=0,
        audit_warnings_1h_cached=0,
        last_trade_entry_ts_cached=None,
    )
    body = await health_summary(_request(state))
    assert body["last_trade_ago_s"] is None


@pytest.mark.asyncio
async def test_strategies_armed_counts_enabled_scored_only():
    """P.78.A4 — ONE definition of "armed" = enabled AND scored. len(slots)
    counted disabled slots and the HELLO_WORLD/MOMENTUM_DEMO stubs, so the
    hero said 11 while DemoLiveStatus said 10. Of the four slots below only
    the enabled+scored one counts."""
    slots = {
        "PAIRS_STAT_ARB": SimpleNamespace(enabled=True),    # scored + enabled ✓
        "RSI2_REVERSION": SimpleNamespace(enabled=False),   # scored, disabled ✗
        "HELLO_WORLD": SimpleNamespace(enabled=True),       # stub ✗
        "MOMENTUM_DEMO": SimpleNamespace(enabled=True),     # stub ✗
    }
    state = SimpleNamespace(
        audit_cache_ready=True,
        audit_errors_1h_cached=0,
        audit_warnings_1h_cached=0,
        last_trade_entry_ts_cached=None,
        orchestrator=SimpleNamespace(slots=slots),
    )
    body = await health_summary(_request(state))
    assert body["strategies_armed"] == 1
