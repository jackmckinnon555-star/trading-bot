"""P.90 Batch 1 — lifecycle core tests.

Pins the behavioral-audit fixes:
  A2  the sizer honors strategy intent (designed max_hold + stop/target)
      instead of silently truncating every strategy to a 90-140 minute
      tier-default scalp with ~1% stops;
  A1  plans whose horizon crosses today's close get GTC bracket legs;
  A5  the EOD pass cancels unfilled entries + flattens INTRADAY rows,
      and exit management dispatches by session;
  C9  an INTRADAY entry whose horizon crosses the close is rejected;
  C10 a re-adopted orphan closes as ORPHAN_RECOVERED, not MAX_HOLD.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.modules.executor.paper import PaperExecutor
from app.modules.risk.config import GUARDRAILS, MAX_HOLD_CAP_SECONDS
from app.modules.risk.sizing import HistoricalStats, RiskSizer, SizerInputs
from app.modules.risk.smart_sizer import SmartSizer, SmartSizerInputs
from app.modules.strategies.orchestrator import StrategyOrchestrator

ET = ZoneInfo("America/New_York")


def _inputs(**kw) -> SizerInputs:
    base = dict(
        symbol="QQQ",
        side="BUY",
        entry_price=500.0,
        atr14=1.0,
        equity=90_000.0,
        five_day_adv_shares=10_000_000.0,
        history=HistoricalStats(),
    )
    base.update(kw)
    return SizerInputs(**base)


# ───────────────────── A2 — strategy intent through the sizer ─────────────────────


def test_multi_day_hint_governs_hold():
    plan = RiskSizer().size(
        _inputs(
            stop_price_override=485.0,
            target_price_override=530.0,
            max_hold_seconds_override=3 * 86400,
            apply_tier_guardrails=False,
        )
    )
    assert plan is not None
    assert plan.max_hold_seconds == 3 * 86400  # NOT 140 minutes


def test_hold_capped_at_platform_max():
    """CROSS_ASSET's 35-day design deliberately truncates to ~5 trading
    days (operator decision, P.90)."""
    plan = RiskSizer().size(
        _inputs(
            stop_price_override=485.0,
            target_price_override=530.0,
            max_hold_seconds_override=35 * 86400,
            apply_tier_guardrails=False,
        )
    )
    assert plan is not None
    assert plan.max_hold_seconds == MAX_HOLD_CAP_SECONDS


def test_no_hint_keeps_tier_default():
    plan = RiskSizer().size(_inputs())
    assert plan is not None
    guard = GUARDRAILS["EXPENSIVE"]
    assert plan.max_hold_seconds == int(guard.max_hold_seconds * 2.0)


def test_multi_day_levels_survive_verbatim_and_shrink_qty():
    """A wide catastrophe stop (−3% on an EXPENSIVE name — way past the
    −1% tier cap) survives for a non-INTRADAY design, and the risk-based
    qty math sizes AGAINST it: wider stop → fewer shares → sane notional
    (the $93k-single-position class shrinks by construction)."""
    wide = RiskSizer().size(
        _inputs(
            stop_price_override=485.0,  # −3%
            target_price_override=545.0,
            apply_tier_guardrails=False,
        )
    )
    tier_clamped = RiskSizer().size(_inputs())  # −1% tier stop path
    assert wide is not None and tier_clamped is not None
    assert wide.stop_price == 485.0
    # 1% risk of 90k = $900; wide per-share risk $15 → 60 shares
    assert wide.qty == 60
    assert wide.qty * wide.entry_price < tier_clamped.qty * tier_clamped.entry_price


def test_intraday_levels_still_tier_clamped():
    plan = RiskSizer().size(
        _inputs(
            stop_price_override=485.0,  # −3%, past the −1% EXPENSIVE cap
            target_price_override=545.0,
            apply_tier_guardrails=True,
        )
    )
    assert plan is not None
    assert plan.stop_price == 495.0  # clamped to entry × (1 − 0.010)


def test_wrong_side_override_refused():
    plan = RiskSizer().size(
        _inputs(stop_price_override=510.0, target_price_override=530.0,
                apply_tier_guardrails=False)
    )
    assert plan is None


def test_smart_sizer_passes_intent_through():
    plan = SmartSizer().size(
        SmartSizerInputs(
            symbol="QQQ",
            side="BUY",
            entry_price=500.0,
            atr14=1.0,
            equity=90_000.0,
            five_day_adv_shares=10_000_000.0,
            history=HistoricalStats(),
            stop_price_override=485.0,
            target_price_override=530.0,
            max_hold_seconds_override=2 * 86400,
            apply_tier_guardrails=False,
        )
    )
    assert plan is not None
    assert plan.max_hold_seconds == 2 * 86400
    assert plan.stop_price == 485.0


# ───────────────────── A1 — GTC selection ─────────────────────


def test_horizon_crossing_close_selects_gtc():
    wed_10am = datetime(2026, 8, 12, 10, 0, tzinfo=ET)
    # 1h hold at 10:00 → inside the session → day-TIF
    assert PaperExecutor._horizon_crosses_close(3600, now_et=wed_10am) is False
    # 2-day hold → crosses the close → GTC
    assert PaperExecutor._horizon_crosses_close(2 * 86400, now_et=wed_10am) is True
    # entered after the close → any positive hold crosses
    wed_1630 = datetime(2026, 8, 12, 16, 30, tzinfo=ET)
    assert PaperExecutor._horizon_crosses_close(60, now_et=wed_1630) is True
    # no horizon → never forces GTC
    assert PaperExecutor._horizon_crosses_close(0, now_et=wed_10am) is False


# ───────────────────── C9 — intraday cross-close entry gate ─────────────────────


def _gate_self(timeframe: str):
    return SimpleNamespace(
        slots={
            "S": SimpleNamespace(strategy=SimpleNamespace(timeframe=timeframe))
        }
    )


def test_intraday_entry_crossing_close_gated():
    fake = _gate_self("INTRADAY")
    prop = SimpleNamespace(strategy_id="S")
    plan = SimpleNamespace(max_hold_seconds=2 * 3600)
    at_1530 = datetime(2026, 8, 12, 15, 30, tzinfo=ET)
    assert (
        StrategyOrchestrator._intraday_horizon_crosses_close(
            fake, prop, plan, now_et=at_1530
        )
        is True
    )


def test_multi_day_entry_crossing_close_passes():
    fake = _gate_self("MULTI_DAY")
    prop = SimpleNamespace(strategy_id="S")
    plan = SimpleNamespace(max_hold_seconds=2 * 86400)
    at_1530 = datetime(2026, 8, 12, 15, 30, tzinfo=ET)
    assert (
        StrategyOrchestrator._intraday_horizon_crosses_close(
            fake, prop, plan, now_et=at_1530
        )
        is False
    )


def test_intraday_entry_inside_session_passes():
    fake = _gate_self("INTRADAY")
    prop = SimpleNamespace(strategy_id="S")
    plan = SimpleNamespace(max_hold_seconds=3600)
    at_10 = datetime(2026, 8, 12, 10, 0, tzinfo=ET)
    assert (
        StrategyOrchestrator._intraday_horizon_crosses_close(
            fake, prop, plan, now_et=at_10
        )
        is False
    )


# ───────────────────── A5 — EOD flatten pass ─────────────────────


class _EodCloser:
    def __init__(self):
        self.calls: list[tuple[int, str]] = []

    async def __call__(self, tid, *, reason):
        self.calls.append((tid, reason))
        return True


def _async_return(value):
    async def _f(*a, **k):
        return value

    return _f


def _eod_self(rows, closer, *, mode="PAPER", strategies=None):
    slots = {
        sid: SimpleNamespace(strategy=SimpleNamespace(timeframe=tf))
        for sid, tf in (strategies or {}).items()
    }
    return SimpleNamespace(
        executor=SimpleNamespace(
            mode=mode,
            trades=SimpleNamespace(list_open=_async_return(rows)),
            close=closer,
        ),
        slots=slots,
    )


def _open_row(tid, *, sm_state="ENTERED", tags=None):
    return SimpleNamespace(
        id=tid,
        sm_state=sm_state,
        signal_tags=tags or [],
        status="OPEN",
    )


@pytest.mark.asyncio
async def test_eod_flattens_intraday_and_cancels_unfilled():
    closer = _EodCloser()
    rows = [
        _open_row(1, sm_state="PENDING_FILL"),
        _open_row(2, tags=["strat:ORB_BREAKOUT"]),
        _open_row(3, tags=["strat:TOM"]),
    ]
    fake = _eod_self(
        rows, closer,
        strategies={"ORB_BREAKOUT": "INTRADAY", "TOM": "MULTI_DAY"},
    )
    at_1556 = datetime(2026, 8, 12, 15, 56, tzinfo=ET)  # Wednesday

    await StrategyOrchestrator._eod_flatten_pass(fake, now_et=at_1556)

    assert (1, "EOD_UNFILLED") in closer.calls
    assert (2, "TIME_FORCED_EOD") in closer.calls
    # MULTI_DAY holds as designed (GTC legs protect it overnight).
    assert all(tid != 3 for tid, _ in closer.calls)


@pytest.mark.asyncio
async def test_eod_before_1555_cancels_unfilled_only():
    closer = _EodCloser()
    rows = [
        _open_row(1, sm_state="PENDING_FILL"),
        _open_row(2, tags=["strat:ORB_BREAKOUT"]),
    ]
    fake = _eod_self(rows, closer, strategies={"ORB_BREAKOUT": "INTRADAY"})
    at_1552 = datetime(2026, 8, 12, 15, 52, tzinfo=ET)

    await StrategyOrchestrator._eod_flatten_pass(fake, now_et=at_1552)

    assert closer.calls == [(1, "EOD_UNFILLED")]


@pytest.mark.asyncio
async def test_eod_pass_noop_in_demo():
    closer = _EodCloser()
    rows = [_open_row(1, sm_state="PENDING_FILL")]
    fake = _eod_self(rows, closer, mode="DEMO")
    at_1556 = datetime(2026, 8, 12, 15, 56, tzinfo=ET)

    await StrategyOrchestrator._eod_flatten_pass(fake, now_et=at_1556)

    assert closer.calls == []


@pytest.mark.asyncio
async def test_exit_management_dispatches_by_session():
    calls: list[str] = []

    async def _rec(name):
        calls.append(name)

    fake = SimpleNamespace(
        rth_only=True,
        _is_rth=lambda: True,
        _sweep_max_hold_from_db=lambda: _rec("sweep"),
        _eod_flatten_pass=lambda: _rec("eod"),
        _offhours_pending_scan=lambda: _rec("offhours"),
    )
    await StrategyOrchestrator._run_exit_management(fake)
    assert calls == ["sweep", "eod"]

    calls.clear()
    fake._is_rth = lambda: False
    await StrategyOrchestrator._run_exit_management(fake)
    assert calls == ["offhours"]


# ───────────────────── C10 — orphan close reason ─────────────────────


class _ReasonRecorder:
    def __init__(self):
        self.calls: list[tuple[int, str]] = []

    async def __call__(self, tid, *, reason):
        self.calls.append((tid, reason))
        return True


@pytest.mark.asyncio
async def test_readopted_orphan_closes_as_orphan_recovered():
    closer = _ReasonRecorder()
    row = SimpleNamespace(
        id=9,
        symbol="LUNR",
        status="OPEN",
        max_hold_seconds=3600,
        entry_time=datetime.now(UTC).replace(tzinfo=None)
        - timedelta(days=9),
        signal_tags=["strat:SMALL_CAP_RUNNER", "orphan_readopted"],
    )
    fake = SimpleNamespace(
        executor=SimpleNamespace(
            trades=SimpleNamespace(list_open=_async_return([row])),
            close=closer,
        ),
        audit=None,
    )
    await StrategyOrchestrator._sweep_max_hold_from_db(fake)
    assert closer.calls == [(9, "ORPHAN_RECOVERED")]


@pytest.mark.asyncio
async def test_normal_row_still_closes_as_max_hold():
    closer = _ReasonRecorder()
    row = SimpleNamespace(
        id=10,
        symbol="QQQ",
        status="OPEN",
        max_hold_seconds=3600,
        entry_time=datetime.now(UTC).replace(tzinfo=None)
        - timedelta(hours=3),
        signal_tags=["strat:IBS_REVERSION"],
    )
    fake = SimpleNamespace(
        executor=SimpleNamespace(
            trades=SimpleNamespace(list_open=_async_return([row])),
            close=closer,
        ),
        audit=None,
    )
    await StrategyOrchestrator._sweep_max_hold_from_db(fake)
    assert closer.calls == [(10, "MAX_HOLD")]
