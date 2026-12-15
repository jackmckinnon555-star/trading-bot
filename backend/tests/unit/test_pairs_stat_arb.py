"""PairsStatArbStrategy tests (P.E.4)."""
from __future__ import annotations
import random
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.modules.strategies.base import PlatformCtx
from app.modules.strategies.pairs_stat_arb import (
    PairsStatArbConfig,
    PairsStatArbStrategy,
)
from app.modules.universe_optimizer.russell_2000 import Russell2000Universe


def _universe() -> Russell2000Universe:
    return Russell2000Universe.load(
        Path(__file__).resolve().parents[1]
        / "fixtures" / "universe" / "russell_2000_subset.json"
    )


def _ctx(
    *,
    md=None,
    regime: str = "BULL",
) -> PlatformCtx:
    return PlatformCtx(
        tenant_id="default",
        now=datetime.now(timezone.utc),
        equity=100_000.0,
        open_positions={},
        regime=regime,
        market_data=md or MagicMock(),
        anthropic=None,
        finnhub=None,
    )


async def _collect(it):
    out = []
    async for x in it:
        out.append(x)
    return out


def _cointegrated_history(seed: int = 7, n: int = 260):
    """Generate (y_history, x_history) that are cointegrated with β≈0.8."""
    rng = random.Random(seed)
    x = [100.0]
    for _ in range(n):
        x.append(x[-1] + rng.gauss(0, 1))
    y = [0.8 * xi + rng.gauss(0, 0.4) for xi in x]
    return y, x


# ─────────────────────────── scan ───────────────────────────


def test_scan_keeps_cointegrated_pairs_only():
    """Build closes for a small universe where two symbols are
    cointegrated — scan should retain them and discard the rest."""
    u = _universe()
    # Pick two healthcare names + one banking name.
    selection = u.select(sectors=["Healthcare"], limit=2) + u.select(
        sectors=["Financials"], limit=1
    )
    closes_by_symbol: dict[str, list[float]] = {}
    y, x = _cointegrated_history(seed=11)
    closes_by_symbol[selection[0].symbol] = y
    closes_by_symbol[selection[1].symbol] = x
    # Independent random walk for the third symbol.
    rng = random.Random(99)
    rw = [50.0]
    for _ in range(260):
        rw.append(rw[-1] + rng.gauss(0, 0.5))
    closes_by_symbol[selection[2].symbol] = rw

    s = PairsStatArbStrategy(
        config=PairsStatArbConfig(
            scan_lookback_bars=200,
            max_pairs_kept=10,
            # The fixture's healthcare names span $4M-$850M ADV; relax the
            # filter so the test universe doesn't get filtered to empty.
            universe_min_adv=0,
            universe_max_adv=None,
        ),
        universe=Russell2000Universe(entries=selection),
    )
    kept = s.scan(closes_by_symbol=closes_by_symbol)
    # The cointegrated healthcare pair should be retained.
    kept_pairs = {(tp.y_symbol, tp.x_symbol) for tp in kept}
    expected = (selection[0].symbol, selection[1].symbol)
    assert expected in kept_pairs or (expected[1], expected[0]) in kept_pairs


def test_scan_skips_when_history_too_short():
    u = _universe()
    selection = u.select(sectors=["Healthcare"], limit=2)
    closes = {sel.symbol: [100.0] * 50 for sel in selection}
    s = PairsStatArbStrategy(
        config=PairsStatArbConfig(
            scan_lookback_bars=200,
            universe_min_adv=0,
            universe_max_adv=None,
        ),
        universe=Russell2000Universe(entries=selection),
    )
    kept = s.scan(closes_by_symbol=closes)
    assert kept == []


# ─────────────────────────── regime gate ───────────────────────────


@pytest.mark.asyncio
async def test_no_emit_when_regime_risk_off():
    s = PairsStatArbStrategy(universe=_universe())
    s._tracked = {("AAPL", "MSFT"): MagicMock()}  # type: ignore[dict-item]
    proposals = await _collect(s.emit_proposals(_ctx(regime="RISK_OFF")))
    assert proposals == []


@pytest.mark.asyncio
async def test_no_emit_when_auto_disabled():
    s = PairsStatArbStrategy(universe=_universe())
    s._auto_disabled = True
    s._tracked = {("AAPL", "MSFT"): MagicMock()}  # type: ignore[dict-item]
    proposals = await _collect(s.emit_proposals(_ctx()))
    assert proposals == []


# ─────────────────────────── auto-disable on consecutive losers ───────────────────────────


@pytest.mark.asyncio
async def test_auto_disable_after_three_consecutive_losers():
    s = PairsStatArbStrategy(
        config=PairsStatArbConfig(consecutive_loser_kill=3),
        universe=_universe(),
    )
    audit = MagicMock()
    audit.record = AsyncMock()
    ctx = _ctx()
    ctx.audit_logger = audit

    for _ in range(3):
        loser = MagicMock(pnl=-100.0)
        await s.on_close(loser, ctx)

    assert s._auto_disabled is True
    actions = [c.kwargs.get("action") for c in audit.record.await_args_list]
    assert "STRATEGY_AUTO_DISABLED" in actions


@pytest.mark.asyncio
async def test_winner_resets_consecutive_loser_count():
    s = PairsStatArbStrategy(
        config=PairsStatArbConfig(consecutive_loser_kill=3),
        universe=_universe(),
    )
    ctx = _ctx()
    await s.on_close(MagicMock(pnl=-50), ctx)
    await s.on_close(MagicMock(pnl=-50), ctx)
    await s.on_close(MagicMock(pnl=200), ctx)  # winner — resets
    await s.on_close(MagicMock(pnl=-50), ctx)
    assert s._consecutive_losers == 1
    assert not s._auto_disabled


# ─────────────────────────── full entry pipeline ───────────────────────────


@pytest.mark.asyncio
async def test_emits_proposal_on_high_z():
    """Manually inject a TrackedPair with z > entry_z → strategy emits."""
    from app.modules.strategies.pairs_stat_arb import TrackedPair
    from app.modules.signals.factors.kalman_hedge import KalmanHedge

    md = MagicMock()
    md.last_bar = MagicMock(
        side_effect=lambda sym: MagicMock(close=100.0)
    )
    s = PairsStatArbStrategy(universe=_universe())

    # KF with non-zero variance so zscore is meaningful.
    kf = KalmanHedge(
        beta=1.0, alpha=0.0, P=0.1,
        spread_mean=0.0, spread_var=4.0, n_seen=100,
    )
    tp = TrackedPair(
        y_symbol="REGN",
        x_symbol="VRTX",
        p_value=0.01,
        hedge_ratio_seed=1.0,
        kf=kf,
    )
    # P.97 A1 — z is now the replay's rolling-window statistic (pstdev of
    # the last 60 PRE-update spreads), not the Kalman's lifetime-Welford
    # variance. Pre-fill a full window with mean 0 / pstdev 2 so the
    # spread of 10 below reads z = 5.
    from collections import deque

    tp.spread_win = deque([2.0, -2.0] * 30, maxlen=60)
    s._tracked = {("REGN", "VRTX"): tp}

    # Force a high z-score by faking spread far from mean.
    # Override _check_entry's z computation by feeding y far above x*β.
    # P.97 review [2] — both legs must carry the SAME bar timestamp: a
    # pair-bar exists only when the legs' 5-min buckets align (staggered
    # arrivals used to append mixed-timestamp spreads).
    md.last_bar = MagicMock(
        side_effect=lambda sym: MagicMock(
            close=110.0 if sym == "REGN" else 100.0, ts="t0"
        )
    )

    proposals = await _collect(s.emit_proposals(_ctx(md=md)))
    # Spread ≈ 110 - 100 = 10 → z ≈ 5σ → entry triggered.
    assert len(proposals) == 1
    p = proposals[0]
    assert p.symbol == "REGN"
    assert p.side == "SELL"  # z > 0 → short y
    assert p.extra["pair_y"] == "REGN"
    assert p.extra["pair_x"] == "VRTX"


# ─────────────────────────── health ───────────────────────────


def test_health_includes_tracking_state():
    s = PairsStatArbStrategy(universe=_universe())
    h = s.health()
    assert "tracked_pairs" in h
    assert "open_positions" in h
    assert "consecutive_losers" in h
    assert "auto_disabled" in h
