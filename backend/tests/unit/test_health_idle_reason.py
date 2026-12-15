"""P.63.B — /api/health/summary derives a single `idle_reason`.

Answers the operator's #1 question — "why isn't the bot trading right now?" —
from existing state, in priority order: killed > paused > breaker > engine-down
> market-closed > all-observing > null (actively trading). Also surfaces
`conviction_last_eval_ago_s` so a stale 6h evaluator is visible (P.63.C).
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.api.health import health_summary


def _request(state) -> SimpleNamespace:
    return SimpleNamespace(app=SimpleNamespace(state=state))


def _engine_state_repo(values: dict):
    async def _get(key):
        return values.get(key)

    return SimpleNamespace(get=AsyncMock(side_effect=_get))


def _state(**overrides):
    base = dict(
        audit_cache_ready=True,
        audit_errors_1h_cached=0,
        audit_warnings_1h_cached=0,
        last_trade_entry_ts_cached=None,
        engine=SimpleNamespace(
            running=True, paused=False, kill=SimpleNamespace(killed=False)
        ),
        engine_state_repo=_engine_state_repo({"breaker_tier": {"tier": "OK"}}),
    )
    base.update(overrides)
    return SimpleNamespace(**base)


@pytest.mark.asyncio
async def test_idle_reason_paused():
    state = _state(
        engine=SimpleNamespace(
            running=True, paused=True, kill=SimpleNamespace(killed=False)
        )
    )
    body = await health_summary(_request(state))
    assert body["idle_reason"] == "paused"
    assert "Resume" in body["idle_detail"]


@pytest.mark.asyncio
async def test_idle_reason_killed_takes_priority():
    state = _state(
        engine=SimpleNamespace(
            running=True, paused=True, kill=SimpleNamespace(killed=True)
        ),
        engine_state_repo=_engine_state_repo(
            {"kill_paused": {"reason": "drawdown_kill: 0.55"}}
        ),
    )
    body = await health_summary(_request(state))
    assert body["idle_reason"] == "kill_switch"
    assert body["idle_detail"]


@pytest.mark.asyncio
async def test_idle_reason_breaker():
    state = _state(
        engine_state_repo=_engine_state_repo(
            {"breaker_tier": {"tier": "FLATTEN", "loss_pct": -5.2}}
        )
    )
    body = await health_summary(_request(state))
    assert body["idle_reason"] == "breaker"
    assert "FLATTEN" in body["idle_detail"]


@pytest.mark.asyncio
async def test_idle_reason_warn_tier_is_not_idle():
    # P.64 fix — WARN (-2%) is notify-only and does NOT halt trading, so it
    # must never set idle_reason="breaker" (which renders a red "not trading
    # right now" banner). With a PROVEN strategy armed the bot is active → null.
    state = _state(
        orchestrator=SimpleNamespace(slots={"PAIRS_STAT_ARB": object()}),
        conviction_gate=SimpleNamespace(is_proven=lambda sid: True),
        engine_state_repo=_engine_state_repo(
            {"breaker_tier": {"tier": "WARN", "loss_pct": -2.0}}
        ),
    )
    body = await health_summary(_request(state))
    assert body["idle_reason"] != "breaker"
    assert body["idle_reason"] is None


@pytest.mark.asyncio
async def test_idle_reason_engine_down():
    state = _state(
        engine=SimpleNamespace(
            running=False, paused=False, kill=SimpleNamespace(killed=False)
        )
    )
    body = await health_summary(_request(state))
    assert body["idle_reason"] == "engine_down"


@pytest.mark.asyncio
async def test_idle_reason_all_locked():
    # P.76 — healthy engine, but every scored strategy is LOCKED ($0).
    state = _state(
        orchestrator=SimpleNamespace(slots={"MOMENTUM_V2": object()}),
        conviction_gate=SimpleNamespace(is_proven=lambda sid: False),
    )
    body = await health_summary(_request(state))
    assert body["idle_reason"] == "all_locked"
    assert "LOCKED" in body["idle_detail"]


@pytest.mark.asyncio
async def test_idle_reason_none_when_actively_trading():
    # A PROVEN scored strategy is armed → not idle.
    state = _state(
        orchestrator=SimpleNamespace(slots={"PAIRS_STAT_ARB": object()}),
        conviction_gate=SimpleNamespace(is_proven=lambda sid: True),
    )
    body = await health_summary(_request(state))
    assert body["idle_reason"] is None
    assert body["idle_detail"] is None


@pytest.mark.asyncio
async def test_conviction_last_eval_ago_s_surfaced():
    naive_now = datetime.now(UTC).replace(tzinfo=None)
    state = _state(last_conviction_eval_ts=naive_now - timedelta(seconds=120))
    body = await health_summary(_request(state))
    assert 110 <= body["conviction_last_eval_ago_s"] <= 130


@pytest.mark.asyncio
async def test_conviction_last_eval_ago_s_null_when_never_run():
    body = await health_summary(_request(_state()))
    assert body["conviction_last_eval_ago_s"] is None


# ── P.63.C — feed-degraded signal ────────────────────────────────────────


@pytest.mark.asyncio
async def test_feed_degraded_when_data_source_simulated():
    state = _state(
        alpaca=SimpleNamespace(data_source="simulated", data_provider="synthetic")
    )
    body = await health_summary(_request(state))
    assert body["feed_degraded"] is True


@pytest.mark.asyncio
async def test_feed_degraded_when_bars_stale(monkeypatch):
    # P.90 B2 — the bar-age clause is RTH-gated; pin "in RTH" so the test
    # isn't dependent on the wall-clock time it happens to run at.
    from app.modules.market_data.alpaca_client import AlpacaClient

    monkeypatch.setattr(AlpacaClient, "_in_rth", staticmethod(lambda now=None: True))
    stale = datetime.now(UTC) - timedelta(seconds=1200)
    state = _state(
        alpaca=SimpleNamespace(
            data_source="live", data_provider="alpaca", _last_real_bar_ts=stale
        )
    )
    body = await health_summary(_request(state))
    assert body["feed_degraded"] is True


@pytest.mark.asyncio
async def test_feed_not_degraded_when_bars_stale_outside_rth(monkeypatch):
    # P.90 B2 — an 8h bar age overnight/weekend is NORMAL, not degraded.
    from app.modules.market_data.alpaca_client import AlpacaClient

    monkeypatch.setattr(AlpacaClient, "_in_rth", staticmethod(lambda now=None: False))
    stale = datetime.now(UTC) - timedelta(hours=8)
    state = _state(
        alpaca=SimpleNamespace(
            data_source="live", data_provider="alpaca", _last_real_bar_ts=stale
        )
    )
    body = await health_summary(_request(state))
    assert body["feed_degraded"] is False


@pytest.mark.asyncio
async def test_feed_not_degraded_when_live_and_fresh():
    state = _state(
        alpaca=SimpleNamespace(
            data_source="live",
            data_provider="alpaca",
            _last_real_bar_ts=datetime.now(UTC),
        )
    )
    body = await health_summary(_request(state))
    assert body["feed_degraded"] is False
