"""P.50 — SMALL_CAP_RUNNER coverage remediation.

P.47's task list claimed a backtest harness + strategy tests shipped,
but neither landed in the tree — this live strategy had ZERO direct
test coverage. These tests pin the bracket math + key gates at the
CURRENT defaults (stop = anchor×(1-0.01), target = entry + 2R,
confidence 0.55 + 0.02×(RVOL-3) capped 0.75) so future tuning (e.g.
the deferred stop_offset 1%→0.5% change) has a regression baseline.

The heavy data plumbing (RVOL history, prior close, spreads) is
monkeypatched at the instance level so the test drives the REAL
emit_proposals gate chain without network or fixtures.
"""
from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

import app.modules.strategies.small_cap_runner as scr_mod
from app.modules.strategies.small_cap_runner import SmallCapRunnerStrategy

ET = ZoneInfo("America/New_York")
# Tuesday 2026-04-28, 11:00 ET — weekday, inside the emit window.
NOW = datetime(2026, 4, 28, 11, 0, tzinfo=ET)


def _universe(sym: str = "TEST"):
    return SimpleNamespace(
        symbols=[sym],
        entries=[
            SimpleNamespace(symbol=sym, sector="TECH", runner_tags=())
        ],
    )


def _bar(close=10.5, high=10.6, low=10.2, volume=1000.0):
    return SimpleNamespace(close=close, high=high, low=low, volume=volume)


def _ctx(bar, *, regime="BULL", now=NOW):
    md = SimpleNamespace(last_bar=lambda sym: bar)
    return SimpleNamespace(
        now=now, regime=regime, market_data=md, tenant_id="default"
    )


def _wire(s: SmallCapRunnerStrategy, monkeypatch, *, prior_close=9.9,
          atr=0.15, prior_bar_high=10.4, rvol=5.0, spread_bps=10.0):
    # P.60.D — atr 0.2 → 0.15 so the _bar() 0.4 range clears the tightened
    # min_range_atr_mult=2.0 gate comfortably (0.4/0.15 ≈ 2.7) without float
    # boundary flakiness at exactly 2.0×.
    """Stub the data-plumbing helpers; the gate chain itself runs real."""
    monkeypatch.setattr(s, "_fetch_prior_close", lambda sym, ctx: prior_close)
    monkeypatch.setattr(s, "_safe_atr", lambda sym, ctx: atr)
    monkeypatch.setattr(
        s, "_get_prior_bar_high", lambda sym, ctx, h: prior_bar_high
    )
    monkeypatch.setattr(s, "_get_rvol_history", lambda sym, ctx: [1.0])
    monkeypatch.setattr(s, "_get_today_bars", lambda sym, ctx: [])
    monkeypatch.setattr(
        s, "_median_spread_bps", lambda sym, ctx: spread_bps
    )
    monkeypatch.setattr(scr_mod, "compute_rvol", lambda *a, **k: rvol)


async def _collect(agen):
    return [p async for p in agen]


@pytest.mark.asyncio
async def test_bracket_math_at_current_defaults(monkeypatch):
    """All gates pass → one BUY with the documented bracket:
    VWAP=(H+L+C)/3=10.4333, anchor=min(VWAP, bar_low)=10.2,
    stop=10.2×0.99=10.098, risk=0.402, target=10.5+2×0.402=11.304,
    confidence=0.55+0.02×(5-3)=0.59."""
    s = SmallCapRunnerStrategy(universe=_universe())
    _wire(s, monkeypatch)
    proposals = await _collect(s.emit_proposals(_ctx(_bar())))
    assert len(proposals) == 1
    p = proposals[0]
    assert p.side == "BUY"
    assert p.bracket.entry_price == pytest.approx(10.5)
    assert p.bracket.stop_price == pytest.approx(10.2 * 0.99)
    risk = 10.5 - 10.2 * 0.99
    assert p.bracket.target_price == pytest.approx(10.5 + 2.0 * risk)
    assert p.confidence == pytest.approx(0.59)


@pytest.mark.asyncio
async def test_confidence_caps_at_075(monkeypatch):
    s = SmallCapRunnerStrategy(universe=_universe())
    _wire(s, monkeypatch, rvol=20.0)  # 0.55 + 0.02×17 = 0.89 → capped
    proposals = await _collect(s.emit_proposals(_ctx(_bar())))
    assert len(proposals) == 1
    assert proposals[0].confidence == pytest.approx(0.75)


@pytest.mark.asyncio
async def test_bear_regime_blocks(monkeypatch):
    s = SmallCapRunnerStrategy(universe=_universe())
    _wire(s, monkeypatch)
    proposals = await _collect(
        s.emit_proposals(_ctx(_bar(), regime="BEAR"))
    )
    assert proposals == []


@pytest.mark.asyncio
async def test_small_gap_blocks(monkeypatch):
    # prior_close 10.3 → gap (10.5-10.3)/10.3 ≈ 1.9% < 5% floor.
    s = SmallCapRunnerStrategy(universe=_universe())
    _wire(s, monkeypatch, prior_close=10.3)
    proposals = await _collect(s.emit_proposals(_ctx(_bar())))
    assert proposals == []


@pytest.mark.asyncio
async def test_one_per_day_per_symbol(monkeypatch):
    s = SmallCapRunnerStrategy(universe=_universe())
    _wire(s, monkeypatch)
    first = await _collect(s.emit_proposals(_ctx(_bar())))
    second = await _collect(s.emit_proposals(_ctx(_bar())))
    assert len(first) == 1
    assert second == []


@pytest.mark.asyncio
async def test_wide_spread_blocks(monkeypatch):
    s = SmallCapRunnerStrategy(universe=_universe())
    _wire(s, monkeypatch, spread_bps=80.0)  # P.60.D — > 25 bps cap
    proposals = await _collect(s.emit_proposals(_ctx(_bar())))
    assert proposals == []


# ─────────────────────────── P.60.D — tightened defaults ───────────────────────────


def test_tightened_config_defaults():
    """P.60.D risk-reducing tightenings (LIVE-readiness; SMALL_CAP stays
    PromotionGate-gated out of LIVE until it proves out)."""
    from app.modules.strategies.small_cap_runner import SmallCapRunnerConfig

    cfg = SmallCapRunnerConfig()
    assert cfg.min_rvol == 4.0           # 3.0 → 4.0
    assert cfg.min_range_atr_mult == 2.0  # 1.5 → 2.0
    assert cfg.max_spread_bps == 25.0     # 50 → 25


@pytest.mark.asyncio
async def test_rvol_below_tightened_min_skips(monkeypatch):
    """An RVOL of 3.5 that passed the old 3.0 floor is now cut by the 4.0 min."""
    s = SmallCapRunnerStrategy(universe=_universe())
    _wire(s, monkeypatch, rvol=3.5)
    proposals = await _collect(s.emit_proposals(_ctx(_bar())))
    assert proposals == []


def test_fetch_prior_close_uses_md_prior_close():
    """P.53 — `_fetch_prior_close` probes `md.prior_close(symbol)`,
    which MarketData now exposes (it used to be missing entirely, so
    this returned None for all 41 symbols and the strategy skipped
    everything with "prior_close unavailable — cannot compute gap")."""
    s = SmallCapRunnerStrategy(universe=_universe())
    md = SimpleNamespace(prior_close=lambda sym: 9.87)
    ctx = SimpleNamespace(market_data=md)
    assert s._fetch_prior_close("TEST", ctx) == pytest.approx(9.87)
