"""P.28.A.2 — Verify each previously-placeholder TUNABLE_PARAMS entry
actually flows through `engine_state.strategy_<id>_tuned_params` →
strategy config → behavior.

Per audit #4, 7 of 12 entries were placeholder. After P.28.A.2 + A1.5,
all 12 should hot-reload via `refresh_params(ctx)` and emit a
`STRATEGY_TUNED_PARAMS_APPLIED` audit row.
"""
from __future__ import annotations
from datetime import datetime, timezone

import pytest

from app.modules.strategies.base import PlatformCtx
from app.modules.strategies.better_momentum import (
    BetterMomentumConfig,
    BetterMomentumStrategy,
)
from app.modules.strategies.calendar_seasonality import (
    CalendarSeasonalityConfig,
    CalendarSeasonalityStrategy,
)
from app.modules.strategies.earnings_short_vol import (
    EarningsShortVolConfig,
    EarningsShortVolStrategy,
)
from app.modules.strategies.pairs_stat_arb import (
    PairsStatArbConfig,
    PairsStatArbStrategy,
)


class _FakeEngineState:
    def __init__(self, initial=None):
        self.store: dict = dict(initial or {})

    async def get(self, key: str):
        return self.store.get(key)

    async def set(self, key: str, value):
        self.store[key] = value


class _FakeAudit:
    def __init__(self):
        self.calls: list[dict] = []

    async def record(self, *, action, user="", payload=None):
        self.calls.append({"action": action, "payload": payload or {}})


def _ctx(es, audit=None) -> PlatformCtx:
    return PlatformCtx(
        tenant_id="default",
        now=datetime.now(timezone.utc),
        equity=50_000.0,
        open_positions={},
        regime="BULL",
        market_data=None,
        anthropic=None,
        finnhub=None,
        audit_logger=audit,
        engine_state_repo=es,
    )


# ─────────────────────────── MOMENTUM_V2 ───────────────────────────


@pytest.mark.asyncio
async def test_momentum_v2_min_score_override_consumed(monkeypatch):
    monkeypatch.setenv("TRA_TUNED_PARAMS_REFRESH_S", "0")
    es = _FakeEngineState(
        initial={"strategy_MOMENTUM_V2_tuned_params": {"min_score": 1.8}}
    )
    s = BetterMomentumStrategy(config=BetterMomentumConfig())
    audit = _FakeAudit()
    await s.refresh_params(_ctx(es, audit))
    assert s.config.min_score == pytest.approx(1.8)


@pytest.mark.asyncio
async def test_momentum_v2_max_spread_bps_override_consumed(monkeypatch):
    monkeypatch.setenv("TRA_TUNED_PARAMS_REFRESH_S", "0")
    es = _FakeEngineState(
        initial={"strategy_MOMENTUM_V2_tuned_params": {"max_spread_bps": 6.5}}
    )
    s = BetterMomentumStrategy(config=BetterMomentumConfig())
    await s.refresh_params(_ctx(es, _FakeAudit()))
    assert s.config.max_spread_bps == pytest.approx(6.5)


@pytest.mark.asyncio
async def test_momentum_v2_atr_stop_mult_override_consumed(monkeypatch):
    monkeypatch.setenv("TRA_TUNED_PARAMS_REFRESH_S", "0")
    es = _FakeEngineState(
        initial={"strategy_MOMENTUM_V2_tuned_params": {"atr_stop_mult": 2.4}}
    )
    s = BetterMomentumStrategy(config=BetterMomentumConfig())
    await s.refresh_params(_ctx(es, _FakeAudit()))
    assert s.config.atr_stop_mult == pytest.approx(2.4)


@pytest.mark.asyncio
async def test_momentum_v2_atr_target_mult_override_consumed(monkeypatch):
    monkeypatch.setenv("TRA_TUNED_PARAMS_REFRESH_S", "0")
    es = _FakeEngineState(
        initial={
            "strategy_MOMENTUM_V2_tuned_params": {"atr_target_mult": 3.5}
        }
    )
    s = BetterMomentumStrategy(config=BetterMomentumConfig())
    await s.refresh_params(_ctx(es, _FakeAudit()))
    assert s.config.atr_target_mult == pytest.approx(3.5)


# ─────────────────────────── CALENDAR_SEASONALITY ───────────────────────────


@pytest.mark.asyncio
async def test_calendar_min_score_override_consumed(monkeypatch):
    """Previously-placeholder min_score now flows through."""
    monkeypatch.setenv("TRA_TUNED_PARAMS_REFRESH_S", "0")
    es = _FakeEngineState(
        initial={
            "strategy_CALENDAR_SEASONALITY_tuned_params": {"min_score": 1.5}
        }
    )
    s = CalendarSeasonalityStrategy(config=CalendarSeasonalityConfig(), events=[])
    await s.refresh_params(_ctx(es, _FakeAudit()))
    assert s.config.min_score == pytest.approx(1.5)


@pytest.mark.asyncio
async def test_calendar_atr_stop_mult_override_consumed(monkeypatch):
    monkeypatch.setenv("TRA_TUNED_PARAMS_REFRESH_S", "0")
    es = _FakeEngineState(
        initial={
            "strategy_CALENDAR_SEASONALITY_tuned_params": {"atr_stop_mult": 2.5}
        }
    )
    s = CalendarSeasonalityStrategy(config=CalendarSeasonalityConfig(), events=[])
    await s.refresh_params(_ctx(es, _FakeAudit()))
    assert s.config.atr_stop_mult == pytest.approx(2.5)


@pytest.mark.asyncio
async def test_calendar_max_spread_bps_override_consumed(monkeypatch):
    """Previously-placeholder max_spread_bps now flows through."""
    monkeypatch.setenv("TRA_TUNED_PARAMS_REFRESH_S", "0")
    es = _FakeEngineState(
        initial={
            "strategy_CALENDAR_SEASONALITY_tuned_params": {"max_spread_bps": 6.0}
        }
    )
    s = CalendarSeasonalityStrategy(config=CalendarSeasonalityConfig(), events=[])
    await s.refresh_params(_ctx(es, _FakeAudit()))
    assert s.config.max_spread_bps == pytest.approx(6.0)


# ─────────────────────────── EARNINGS_SHORT_VOL ───────────────────────────


@pytest.mark.asyncio
async def test_earnings_credit_to_width_ratio_min_override_consumed(monkeypatch):
    monkeypatch.setenv("TRA_TUNED_PARAMS_REFRESH_S", "0")
    es = _FakeEngineState(
        initial={
            "strategy_EARNINGS_SHORT_VOL_tuned_params": {
                "credit_to_width_ratio_min": 0.25
            }
        }
    )
    s = EarningsShortVolStrategy(config=EarningsShortVolConfig())
    await s.refresh_params(_ctx(es, _FakeAudit()))
    assert s.config.credit_to_width_ratio_min == pytest.approx(0.25)


@pytest.mark.asyncio
async def test_earnings_iv_rank_floor_override_consumed(monkeypatch):
    monkeypatch.setenv("TRA_TUNED_PARAMS_REFRESH_S", "0")
    es = _FakeEngineState(
        initial={
            "strategy_EARNINGS_SHORT_VOL_tuned_params": {"iv_rank_floor": 70.0}
        }
    )
    s = EarningsShortVolStrategy(config=EarningsShortVolConfig())
    await s.refresh_params(_ctx(es, _FakeAudit()))
    assert s.config.iv_rank_floor == pytest.approx(70.0)


@pytest.mark.asyncio
async def test_earnings_cooldown_per_name_days_override_consumed(monkeypatch):
    monkeypatch.setenv("TRA_TUNED_PARAMS_REFRESH_S", "0")
    es = _FakeEngineState(
        initial={
            "strategy_EARNINGS_SHORT_VOL_tuned_params": {
                "cooldown_per_name_days": 60.0
            }
        }
    )
    s = EarningsShortVolStrategy(config=EarningsShortVolConfig())
    await s.refresh_params(_ctx(es, _FakeAudit()))
    assert s.config.cooldown_per_name_days == pytest.approx(60.0)


# ─────────────────────────── PAIRS_STAT_ARB ───────────────────────────


@pytest.mark.asyncio
async def test_pairs_zscore_entry_override_consumed(monkeypatch):
    monkeypatch.setenv("TRA_TUNED_PARAMS_REFRESH_S", "0")
    es = _FakeEngineState(
        initial={
            "strategy_PAIRS_STAT_ARB_tuned_params": {"zscore_entry": 2.5}
        }
    )
    s = PairsStatArbStrategy(config=PairsStatArbConfig())
    await s.refresh_params(_ctx(es, _FakeAudit()))
    # Override flows into config.zscore_entry
    assert s.config.zscore_entry == pytest.approx(2.5)


@pytest.mark.asyncio
async def test_pairs_max_hold_days_override_consumed(monkeypatch):
    monkeypatch.setenv("TRA_TUNED_PARAMS_REFRESH_S", "0")
    es = _FakeEngineState(
        initial={
            "strategy_PAIRS_STAT_ARB_tuned_params": {"max_hold_days": 14}
        }
    )
    s = PairsStatArbStrategy(config=PairsStatArbConfig())
    await s.refresh_params(_ctx(es, _FakeAudit()))
    assert s.config.max_hold_days == 14


# ─────────────────────── audit row coverage ───────────────────────


@pytest.mark.asyncio
async def test_each_strategy_emits_strategy_tuned_params_applied_audit(
    monkeypatch,
):
    """Verify the audit row pattern is consistent across all 4 strategies."""
    monkeypatch.setenv("TRA_TUNED_PARAMS_REFRESH_S", "0")

    cases = [
        (
            BetterMomentumStrategy(config=BetterMomentumConfig()),
            "strategy_MOMENTUM_V2_tuned_params",
            {"min_score": 1.7},
        ),
        (
            CalendarSeasonalityStrategy(
                config=CalendarSeasonalityConfig(), events=[]
            ),
            "strategy_CALENDAR_SEASONALITY_tuned_params",
            {"min_score": 1.0},
        ),
        (
            EarningsShortVolStrategy(config=EarningsShortVolConfig()),
            "strategy_EARNINGS_SHORT_VOL_tuned_params",
            {"iv_rank_floor": 50.0},
        ),
        (
            PairsStatArbStrategy(config=PairsStatArbConfig()),
            "strategy_PAIRS_STAT_ARB_tuned_params",
            {"zscore_entry": 2.5},
        ),
    ]
    for strat, key, override in cases:
        es = _FakeEngineState(initial={key: override})
        audit = _FakeAudit()
        await strat.refresh_params(_ctx(es, audit))
        actions = [c["action"] for c in audit.calls]
        assert (
            "STRATEGY_TUNED_PARAMS_APPLIED" in actions
        ), f"missing audit for {strat.id}: {actions}"
