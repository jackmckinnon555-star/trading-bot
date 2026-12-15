"""BetterMomentumStrategy unit tests — verifies each P.11.3 change.

Per pivot plan §P.11.41 step 8: code-review checklist confirms each item
is wired AND verified by test.
"""
from __future__ import annotations
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import pytest

from app.modules.strategies.base import PlatformCtx
from app.modules.strategies.better_momentum import (
    BetterMomentumConfig,
    BetterMomentumStrategy,
)


ET = ZoneInfo("America/New_York")


# ─────────────────────────── helpers ───────────────────────────


def _md(closes_per_symbol: dict[str, list[float]] | None = None,
        atrs: dict[str, float] | None = None,
        last_bars: dict[str, Any] | None = None,
        spreads: dict[str, float] | None = None) -> Any:
    md = MagicMock()
    md.update_subscriptions = AsyncMock()
    md.atr = MagicMock(side_effect=lambda s: (atrs or {}).get(s, 1.0))
    md.closes = MagicMock(
        side_effect=lambda s, timeframe="5Min": (closes_per_symbol or {}).get(s, [])
    )
    md.last_bar = MagicMock(side_effect=lambda s, **kw: (last_bars or {}).get(s))
    if spreads is not None:
        md.median_spread_bps = MagicMock(
            side_effect=lambda s: spreads.get(s)
        )
    return md


def _ctx(
    *,
    md=None,
    regime: str | None = "BULL",
    now_et: datetime | None = None,
    finnhub=None,
) -> PlatformCtx:
    now_et = now_et or datetime(2026, 4, 27, 11, 0, tzinfo=ET)  # midday Mon
    return PlatformCtx(
        tenant_id="default",
        now=now_et.astimezone(timezone.utc),
        equity=100_000.0,
        open_positions={},
        regime=regime,
        market_data=md or _md(),
        anthropic=None,
        finnhub=finnhub,
        audit_logger=None,
    )


def _scored(symbol: str, score: float, last_price: float = 100.0):
    obj = MagicMock()
    obj.symbol = symbol
    obj.score = score
    obj.last_price = last_price
    obj.tags = ["momentum"]
    obj.rank = 1
    return obj


def _patch_engine(strategy: BetterMomentumStrategy, scored: list):
    """Replace SignalEngine with a deterministic stub yielding `scored`."""
    eng = MagicMock()
    eng.set_regime = MagicMock()
    eng.score_universe = MagicMock(return_value=scored)
    strategy._signal_engine = eng


async def _collect(it):
    out = []
    async for x in it:
        out.append(x)
    return out


# ─────────────────────────── change #1 — regime gate ───────────────────────────


@pytest.mark.asyncio
async def test_skips_when_regime_is_choppy():
    s = BetterMomentumStrategy(universe=["AAPL"])
    _patch_engine(s, [_scored("AAPL", 2.0)])
    ctx = _ctx(regime="CHOPPY")
    proposals = await _collect(s.emit_proposals(ctx))
    assert proposals == []


@pytest.mark.asyncio
async def test_emits_when_regime_is_bull():
    s = BetterMomentumStrategy(universe=["AAPL"])
    _patch_engine(s, [_scored("AAPL", 2.0)])
    proposals = await _collect(s.emit_proposals(_ctx(regime="BULL")))
    assert len(proposals) == 1


@pytest.mark.asyncio
async def test_emits_when_regime_is_unknown():
    """UNKNOWN included by default per P.11.40 (saves ~10% trade count)."""
    s = BetterMomentumStrategy(universe=["AAPL"])
    _patch_engine(s, [_scored("AAPL", 2.0)])
    proposals = await _collect(s.emit_proposals(_ctx(regime="UNKNOWN")))
    assert len(proposals) == 1


# ─────────────────────────── change #7 — time-of-day filter ───────────────────────────


@pytest.mark.asyncio
async def test_skips_first_15min_of_rth():
    """P.50 — open skip is 15 min (was 30 while the feed was delayed):
    9:40 ET is still inside the skip window → no proposals."""
    s = BetterMomentumStrategy(universe=["AAPL"])
    _patch_engine(s, [_scored("AAPL", 2.0)])
    early = datetime(2026, 4, 27, 9, 40, tzinfo=ET)
    proposals = await _collect(s.emit_proposals(_ctx(now_et=early)))
    assert proposals == []


@pytest.mark.asyncio
async def test_emits_after_15min_skip():
    """P.50 — 9:46 ET is past the 15-min skip → emits. Under the old
    30-min skip this case was silent; pins the new boundary."""
    s = BetterMomentumStrategy(universe=["AAPL"])
    _patch_engine(s, [_scored("AAPL", 2.0)])
    after_skip = datetime(2026, 4, 27, 9, 46, tzinfo=ET)
    proposals = await _collect(s.emit_proposals(_ctx(now_et=after_skip)))
    assert len(proposals) == 1


@pytest.mark.asyncio
async def test_skips_last_30min_of_rth():
    s = BetterMomentumStrategy(universe=["AAPL"])
    _patch_engine(s, [_scored("AAPL", 2.0)])
    late = datetime(2026, 4, 27, 15, 45, tzinfo=ET)
    proposals = await _collect(s.emit_proposals(_ctx(now_et=late)))
    assert proposals == []


@pytest.mark.asyncio
async def test_emits_inside_emit_window():
    s = BetterMomentumStrategy(universe=["AAPL"])
    _patch_engine(s, [_scored("AAPL", 2.0)])
    midday = datetime(2026, 4, 27, 12, 0, tzinfo=ET)
    proposals = await _collect(s.emit_proposals(_ctx(now_et=midday)))
    assert len(proposals) == 1


@pytest.mark.asyncio
async def test_skips_weekends():
    s = BetterMomentumStrategy(universe=["AAPL"])
    _patch_engine(s, [_scored("AAPL", 2.0)])
    sat = datetime(2026, 4, 25, 12, 0, tzinfo=ET)
    proposals = await _collect(s.emit_proposals(_ctx(now_et=sat)))
    assert proposals == []


# ─────────────────────────── change #4 — vol-targeting ───────────────────────────


@pytest.mark.asyncio
async def test_vol_target_smaller_position_for_high_vol_name():
    s = BetterMomentumStrategy(universe=["AAPL"])
    # P.60.C — this test is about vol-targeting, not the entry gate; the
    # oscillating series can land anywhere in its range, so neutralize the
    # pullback band here.
    s.config.pullback_min_range_pos = 0.0
    s.config.pullback_max_range_pos = 1.0
    # Insert deliberate volatile closes (5% step changes) → high realized vol
    # → multiplier should hit clip_lo (0.25).
    closes_high = [100.0]
    for i in range(40):
        closes_high.append(closes_high[-1] * (1 + (0.05 if i % 2 == 0 else -0.05)))
    md = _md(closes_per_symbol={"AAPL": closes_high}, atrs={"AAPL": 1.0})
    _patch_engine(s, [_scored("AAPL", 2.0)])
    proposals = await _collect(s.emit_proposals(_ctx(md=md)))
    assert len(proposals) == 1
    sized_pct = proposals[0].size_hint.fraction_equity
    # base 0.005 × clip_lo 0.25 = 0.00125
    assert sized_pct == pytest.approx(0.005 * 0.25, abs=1e-6)


@pytest.mark.asyncio
async def test_vol_target_larger_position_for_calm_name():
    s = BetterMomentumStrategy(universe=["AAPL"])
    # P.60.C — this test is about vol-targeting, not the entry gate; the calm
    # series is monotonic (last = high), so neutralize the pullback gate here.
    s.config.pullback_max_range_pos = 1.0
    # Steady 0.02% step → low realized vol → multiplier hits clip_hi (4.0).
    closes_low = [100.0 + 0.02 * i for i in range(40)]
    md = _md(closes_per_symbol={"AAPL": closes_low}, atrs={"AAPL": 1.0})
    _patch_engine(s, [_scored("AAPL", 2.0)])
    proposals = await _collect(s.emit_proposals(_ctx(md=md)))
    assert len(proposals) == 1
    sized_pct = proposals[0].size_hint.fraction_equity
    assert sized_pct == pytest.approx(0.005 * 4.0, abs=1e-6)


@pytest.mark.asyncio
async def test_vol_target_neutral_when_insufficient_data():
    s = BetterMomentumStrategy(universe=["AAPL"])
    # Only 3 closes → too short for 20-bar lookback → multiplier 1.0.
    md = _md(closes_per_symbol={"AAPL": [100.0, 101.0, 100.5]}, atrs={"AAPL": 1.0})
    _patch_engine(s, [_scored("AAPL", 2.0)])
    proposals = await _collect(s.emit_proposals(_ctx(md=md)))
    assert len(proposals) == 1
    sized_pct = proposals[0].size_hint.fraction_equity
    assert sized_pct == pytest.approx(0.005, abs=1e-6)


# ─────────────────────────── change #9 — spread filter ───────────────────────────


@pytest.mark.asyncio
async def test_spread_filter_rejects_wide_spread_names():
    s = BetterMomentumStrategy(universe=["WIDE"])
    md = _md(
        closes_per_symbol={"WIDE": []},
        atrs={"WIDE": 1.0},
        spreads={"WIDE": 12.0},  # 12 bps > 8 bps default cutoff
    )
    _patch_engine(s, [_scored("WIDE", 2.0)])
    proposals = await _collect(s.emit_proposals(_ctx(md=md)))
    assert proposals == []


@pytest.mark.asyncio
async def test_spread_filter_accepts_tight_spread_names():
    s = BetterMomentumStrategy(universe=["TIGHT"])
    md = _md(
        closes_per_symbol={"TIGHT": []},
        atrs={"TIGHT": 1.0},
        spreads={"TIGHT": 4.0},  # 4 bps < 8 bps default
    )
    _patch_engine(s, [_scored("TIGHT", 2.0)])
    proposals = await _collect(s.emit_proposals(_ctx(md=md)))
    assert len(proposals) == 1


@pytest.mark.asyncio
async def test_spread_filter_no_op_when_marketdata_lacks_spread():
    """When MarketData has no spread API, the filter passes everything."""
    s = BetterMomentumStrategy(universe=["AAPL"])
    md = _md(closes_per_symbol={"AAPL": []}, atrs={"AAPL": 1.0})
    # No median_spread_bps attached
    if hasattr(md, "median_spread_bps"):
        delattr(md, "median_spread_bps")
    _patch_engine(s, [_scored("AAPL", 2.0)])
    proposals = await _collect(s.emit_proposals(_ctx(md=md)))
    assert len(proposals) == 1


# ─────────────────────────── change #5 — stop tightening ───────────────────────────


@pytest.mark.asyncio
async def test_on_intraday_tick_audits_when_adverse_drift_threshold_tripped():
    s = BetterMomentumStrategy(universe=["AAPL"])
    # Configure a short grace period for the test.
    s.config = BetterMomentumConfig(
        tightening_grace_minutes=0,
    )

    audit = MagicMock()
    audit.record = AsyncMock()
    md = MagicMock()
    md.last_bar = MagicMock(return_value=MagicMock(close=99.0))  # -1% from 100
    md.atr = MagicMock(return_value=1.0)

    ctx = PlatformCtx(
        tenant_id="default",
        now=datetime(2026, 4, 27, 12, 0, tzinfo=timezone.utc),
        equity=100_000.0,
        open_positions={},
        regime="BULL",
        market_data=md,
        anthropic=None,
        finnhub=None,
        audit_logger=audit,
    )

    trade = MagicMock()
    trade.id = 1
    trade.symbol = "AAPL"
    trade.side = "BUY"
    trade.entry_price = 100.0
    trade.entry_time = datetime(2026, 4, 27, 11, 0, tzinfo=timezone.utc)

    await s.on_intraday_tick(trade, ctx)
    assert audit.record.called
    payload = audit.record.call_args.kwargs["payload"]
    assert payload["trade_id"] == 1
    assert payload["unrealized_pct"] < 0


@pytest.mark.asyncio
async def test_on_intraday_tick_respects_grace_period():
    s = BetterMomentumStrategy(universe=["AAPL"])
    s.config = BetterMomentumConfig(tightening_grace_minutes=30)

    audit = MagicMock()
    audit.record = AsyncMock()
    md = MagicMock()
    md.last_bar = MagicMock(return_value=MagicMock(close=99.0))
    md.atr = MagicMock(return_value=1.0)

    ctx = PlatformCtx(
        tenant_id="default",
        now=datetime(2026, 4, 27, 12, 0, tzinfo=timezone.utc),
        equity=100_000.0,
        open_positions={},
        regime="BULL",
        market_data=md,
        anthropic=None,
        finnhub=None,
        audit_logger=audit,
    )

    trade = MagicMock()
    trade.id = 1
    trade.symbol = "AAPL"
    trade.side = "BUY"
    trade.entry_price = 100.0
    # Entered 5 minutes ago — within the 30-minute grace.
    trade.entry_time = ctx.now - timedelta(minutes=5)

    await s.on_intraday_tick(trade, ctx)
    audit.record.assert_not_called()


# ─────────────────────────── P.60.C — pullback entry gate ───────────────────────────


@pytest.mark.asyncio
async def test_pullback_gate_blocks_at_recent_high():
    """A strong name sitting AT its recent intraday high is the extended top
    that mean-reverts — the re-engineered entry skips it."""
    s = BetterMomentumStrategy(universe=["AAPL"])
    at_high = [100.0 + i for i in range(15)]  # monotonic up; last = the high
    md = _md(closes_per_symbol={"AAPL": at_high}, atrs={"AAPL": 1.0})
    _patch_engine(s, [_scored("AAPL", 2.0)])
    proposals = await _collect(s.emit_proposals(_ctx(md=md)))
    assert proposals == []


@pytest.mark.asyncio
async def test_pullback_gate_allows_dip_off_high():
    """A strong name that has pulled back into the lower part of its recent
    range enters."""
    s = BetterMomentumStrategy(universe=["AAPL"])
    series = [100.0 + i for i in range(12)] + [108.0, 105.0]  # pulled back off 111
    md = _md(closes_per_symbol={"AAPL": series}, atrs={"AAPL": 1.0})
    _patch_engine(s, [_scored("AAPL", 2.0)])
    proposals = await _collect(s.emit_proposals(_ctx(md=md)))
    assert len(proposals) == 1


@pytest.mark.asyncio
async def test_pullback_gate_blocks_at_recent_low():
    """A strong name diving to a fresh intraday LOW is a breakdown / falling
    knife, not a healthy pullback — the band's lower bound skips it (p41.9.1)."""
    s = BetterMomentumStrategy(universe=["AAPL"])
    at_low = [111.0 - i for i in range(14)]  # monotonic down; last = the low
    md = _md(closes_per_symbol={"AAPL": at_low}, atrs={"AAPL": 1.0})
    _patch_engine(s, [_scored("AAPL", 2.0)])
    proposals = await _collect(s.emit_proposals(_ctx(md=md)))
    assert proposals == []


@pytest.mark.asyncio
async def test_pullback_gate_passes_during_warmup():
    """Too few bars (warmup) → the gate passes so it never silently zeroes
    emission."""
    s = BetterMomentumStrategy(universe=["AAPL"])
    md = _md(closes_per_symbol={"AAPL": [100.0, 101.0, 102.0]}, atrs={"AAPL": 1.0})
    _patch_engine(s, [_scored("AAPL", 2.0)])
    proposals = await _collect(s.emit_proposals(_ctx(md=md)))
    assert len(proposals) == 1


# ─────────────────────────── general / smoke ───────────────────────────


@pytest.mark.asyncio
async def test_score_below_threshold_is_skipped():
    s = BetterMomentumStrategy(universe=["AAPL"])
    _patch_engine(s, [_scored("AAPL", 0.5)])
    proposals = await _collect(s.emit_proposals(_ctx()))
    assert proposals == []


@pytest.mark.asyncio
async def test_per_symbol_cooldown_blocks_repeat_emit():
    s = BetterMomentumStrategy(universe=["AAPL"])
    _patch_engine(s, [_scored("AAPL", 2.0)])
    ctx = _ctx()
    first = await _collect(s.emit_proposals(ctx))
    assert len(first) == 1
    # Second call inside cooldown window → suppressed.
    second = await _collect(s.emit_proposals(ctx))
    assert second == []


@pytest.mark.asyncio
async def test_proposal_carries_strategy_metadata():
    s = BetterMomentumStrategy(universe=["AAPL"])
    _patch_engine(s, [_scored("AAPL", 2.0)])
    proposals = await _collect(s.emit_proposals(_ctx()))
    assert len(proposals) == 1
    p = proposals[0]
    assert p.strategy_id == "MOMENTUM_V2"
    assert p.extra["regime_at_entry"] == "BULL"
    assert "vol_mult" in p.extra
    assert p.extra["partial_profit_atr_mult"] == pytest.approx(1.5)
