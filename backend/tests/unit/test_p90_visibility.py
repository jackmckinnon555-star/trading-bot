"""P.90 Batch 4 (B2) — feed watchdog + health-rollup extensions.

Pins the new operator-visibility contract:
  * `is_critical_audit_action` — the action set that forces a red badge
    (failed close / re-adopted orphan / kill engaged / real-money lockout /
    emit storm), with the DEMO-bypass variants excluded.
  * /api/health/summary rollup — engine-down and any critical event in the
    past hour are RED; feed_degraded / all-locked / stale conviction
    evaluator are AMBER.
  * AlpacaClient's feed watchdog — `_in_rth` clock math and the
    `data_source` property (boot grace, stale-in-RTH degraded, off-hours
    staleness is normal).
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.api.health import health_summary, is_critical_audit_action
from app.modules.market_data.alpaca_client import AlpacaClient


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
        audit_critical_1h_cached=0,
        last_trade_entry_ts_cached=None,
        engine=SimpleNamespace(
            running=True, paused=False, kill=SimpleNamespace(killed=False)
        ),
        engine_state_repo=_engine_state_repo({"breaker_tier": {"tier": "OK"}}),
    )
    base.update(overrides)
    return SimpleNamespace(**base)


# ── is_critical_audit_action ─────────────────────────────────────────────


@pytest.mark.parametrize(
    "action",
    [
        "TRADE_CLOSE_FAILED",
        "RECONCILED_ORPHAN_READOPTED",
        "DAILY_LOSS_KILL_FLAG_WRITTEN",
        "KILL_SWITCH_ENGAGED",
        "KILL_SWITCH_ENGAGED_API",
        "STRATEGY_EMIT_STORM_AUTO_DISABLE",
    ],
)
def test_critical_actions_match(action):
    assert is_critical_audit_action(action) is True


@pytest.mark.parametrize(
    "action",
    [
        "",
        "DAILY_LOSS_KILL_FLAG_SKIPPED_DEMO",  # DEMO bypass — not critical
        "DAILY_LOSS_KILL_SKIPPED_DEMO",
        "KILL_SWITCH_CLEARED_API",  # clearing a kill is recovery, not damage
        "LIVE_TRADING_KILL_FLAG_CLEARED",
        "STRATEGY_TRADE_SUBMITTED",
        "BASELINE_BOOK_PAUSED",
    ],
)
def test_non_critical_actions_do_not_match(action):
    assert is_critical_audit_action(action) is False


# ── rollup: RED triggers ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_engine_down_is_red():
    state = _state(
        engine=SimpleNamespace(
            running=False, paused=False, kill=SimpleNamespace(killed=False)
        )
    )
    body = await health_summary(_request(state))
    assert body["overall"] == "red"
    assert "engine_not_running" in body["reasons"]
    assert body["idle_reason"] == "engine_down"


@pytest.mark.asyncio
async def test_critical_event_in_past_hour_is_red():
    state = _state(audit_critical_1h_cached=2)
    body = await health_summary(_request(state))
    assert body["overall"] == "red"
    assert "critical_events_1h_2" in body["reasons"]
    assert body["critical_1h"] == 2


@pytest.mark.asyncio
async def test_no_critical_events_stays_green():
    state = _state(
        orchestrator=SimpleNamespace(slots={"PAIRS_STAT_ARB": object()}),
        conviction_gate=SimpleNamespace(is_proven=lambda sid: True),
    )
    body = await health_summary(_request(state))
    assert body["overall"] == "green"
    assert body["critical_1h"] == 0


# ── rollup: AMBER triggers ───────────────────────────────────────────────


@pytest.mark.asyncio
async def test_feed_degraded_is_amber():
    state = _state(
        alpaca=SimpleNamespace(data_source="degraded", data_provider="alpaca")
    )
    body = await health_summary(_request(state))
    assert body["overall"] == "amber"
    assert "feed_degraded" in body["reasons"]


@pytest.mark.asyncio
async def test_all_locked_is_amber():
    state = _state(
        orchestrator=SimpleNamespace(slots={"MOMENTUM_V2": object()}),
        conviction_gate=SimpleNamespace(is_proven=lambda sid: False),
    )
    body = await health_summary(_request(state))
    assert body["idle_reason"] == "all_locked"
    assert body["overall"] == "amber"
    assert "all_strategies_locked" in body["reasons"]


@pytest.mark.asyncio
async def test_stale_conviction_eval_is_amber():
    naive_now = datetime.now(UTC).replace(tzinfo=None)
    state = _state(last_conviction_eval_ts=naive_now - timedelta(hours=14))
    body = await health_summary(_request(state))
    assert body["overall"] == "amber"
    assert any(r.startswith("conviction_eval_stale_") for r in body["reasons"])


@pytest.mark.asyncio
async def test_fresh_conviction_eval_not_amber():
    naive_now = datetime.now(UTC).replace(tzinfo=None)
    state = _state(last_conviction_eval_ts=naive_now - timedelta(minutes=5))
    body = await health_summary(_request(state))
    assert body["overall"] == "green"


@pytest.mark.asyncio
async def test_never_run_conviction_eval_not_amber():
    # None at boot (no eval yet) deliberately does not trip the stale check.
    body = await health_summary(_request(_state()))
    assert body["overall"] == "green"


# ── AlpacaClient feed watchdog ───────────────────────────────────────────
# 2026-08-12 is a Wednesday; 2026-08-15 is a Saturday.


def test_in_rth_true_midday_weekday():
    # 15:00 UTC = 11:00 ET (EDT) on a Wednesday.
    assert AlpacaClient._in_rth(datetime(2026, 8, 12, 15, 0, tzinfo=UTC))


def test_in_rth_false_premarket():
    # 09:00 UTC = 05:00 ET.
    assert not AlpacaClient._in_rth(datetime(2026, 8, 12, 9, 0, tzinfo=UTC))


def test_in_rth_false_weekend():
    assert not AlpacaClient._in_rth(datetime(2026, 8, 15, 15, 0, tzinfo=UTC))


def _bare_client(**attrs) -> AlpacaClient:
    """Uninitialised instance — the data_source property only reads
    `_last_real_bar_ts` + the `_in_rth` staticmethod."""
    obj = AlpacaClient.__new__(AlpacaClient)
    for k, v in attrs.items():
        setattr(obj, k, v)
    return obj


def test_data_source_live_before_first_bar():
    assert _bare_client(_last_real_bar_ts=None).data_source == "live"


def test_data_source_live_when_fresh():
    c = _bare_client(_last_real_bar_ts=datetime.now(UTC))
    assert c.data_source == "live"


def test_data_source_degraded_when_stale_in_rth(monkeypatch):
    monkeypatch.setattr(
        AlpacaClient, "_in_rth", staticmethod(lambda now=None: True)
    )
    c = _bare_client(_last_real_bar_ts=datetime.now(UTC) - timedelta(seconds=1200))
    assert c.data_source == "degraded"


def test_data_source_live_when_stale_outside_rth(monkeypatch):
    monkeypatch.setattr(
        AlpacaClient, "_in_rth", staticmethod(lambda now=None: False)
    )
    c = _bare_client(_last_real_bar_ts=datetime.now(UTC) - timedelta(hours=9))
    assert c.data_source == "live"
