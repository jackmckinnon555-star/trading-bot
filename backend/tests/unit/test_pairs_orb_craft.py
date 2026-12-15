"""P.70.C — a-priori-sound stat-arb / breakout craft (NOT entry-param tuning).

PAIRS_STAT_ARB: structural-break eviction (a de-cointegrated pair stops taking
new entries) + a half-life-aware hold horizon (the bracket max-hold tightens
toward ~2× the OBSERVED OU half-life, never beyond the existing cap).
ORB_BREAKOUT: volume confirmation, an activated breakout-strength floor, and a
dead-flat-open skip.

These levers leave entry_z / reward_multiple / hold_timeout_days / ADV bands
ALONE — they evict structurally-broken pairs and filter noise pokes, not change
when a sound setup enters.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.modules.signals.factors.kalman_hedge import KalmanHedge
from app.modules.strategies.orb_breakout import ORBBreakoutStrategy
from app.modules.strategies.pairs_stat_arb import (
    PairsStatArbConfig,
    PairsStatArbStrategy,
    TrackedPair,
    estimate_half_life_bars,
)

ET = ZoneInfo("America/New_York")


# ─────────────────────── half-life estimator ───────────────────────


def test_half_life_of_known_ar1():
    # Build an exact AR(1) with φ=0.9 (no noise) → half-life = -ln2/ln0.9.
    phi = 0.9
    s = [10.0]
    for _ in range(200):
        s.append(phi * s[-1])
    hl = estimate_half_life_bars(s)
    assert hl == pytest.approx(-math.log(2.0) / math.log(phi), rel=0.05)


def test_half_life_zero_for_short_series():
    assert estimate_half_life_bars([1.0, 2.0, 3.0]) == 0.0


def test_half_life_zero_for_flat_series():
    # A flat spread de-means to all-zeros → degenerate denominator → 0.0.
    assert estimate_half_life_bars([5.0] * 50) == 0.0


def test_half_life_large_for_near_unit_root():
    # A barely-reverting series (φ→1) yields a very long half-life — honest:
    # it's effectively non-tradeable. The scan's rank key penalizes it via
    # hl_frac=min(1, hl/lookback), so it sorts to the bottom rather than being
    # silently dropped.
    s = [10.0]
    for _ in range(300):
        s.append(0.999 * s[-1] + 0.0001)  # φ=0.999 → half-life ≈ 693 bars
    assert estimate_half_life_bars(s) > 100.0


# ─────────────────────── PAIRS structural break ───────────────────────


@dataclass
class _PairBar:
    close: float
    # P.97 A1 — the tick gates the Kalman/z on a genuine NEW bar via the
    # bar's ts; a ts-less bar is treated as "no new bar".
    ts: object = "t0"


@dataclass
class _PairMD:
    closes: dict[str, float]

    def last_bar(self, symbol: str):
        v = self.closes.get(symbol)
        return _PairBar(close=v) if v is not None else None

    def recent_bars(self, symbol: str, n: int):
        return []


def _kf(*, spread_mean: float = 0.0, spread_var: float = 1.0, n_seen: int = 30):
    kf = KalmanHedge()
    kf.alpha = 0.0
    kf.beta = 1.0
    kf.spread_mean = spread_mean
    kf.spread_var = spread_var
    kf.n_seen = n_seen
    return kf


def _pairs_ctx(md, regime: str = "BULL"):
    return SimpleNamespace(
        tenant_id="default",
        now=datetime(2026, 6, 30, 15, 0, tzinfo=UTC),
        regime=regime,
        market_data=md,
        audit_logger=None,
    )


async def _collect(it):
    out = []
    async for p in it:
        out.append(p)
    return out


@pytest.mark.asyncio
async def test_structural_break_evicts_pair_on_extreme_z():
    s = PairsStatArbStrategy(config=PairsStatArbConfig())
    tp = TrackedPair(
        y_symbol="AAA", x_symbol="BBB", p_value=0.01,
        hedge_ratio_seed=1.0, kf=_kf(spread_var=1.0),
        scan_spread_var=1.0,
    )
    # P.97 A1 — z is the rolling-window statistic now; pre-fill a full
    # window with mean 0 / pstdev 1 so the spread of 7 reads z = 7.
    from collections import deque

    tp.spread_win = deque([1.0, -1.0] * 30, maxlen=60)
    s._tracked = {("AAA", "BBB"): tp}
    # spread = y - x = 107 - 100 = 7 → z = 7σ > structural_break_z (6).
    md = _PairMD({"AAA": 107.0, "BBB": 100.0})
    props = await _collect(s.emit_proposals(_pairs_ctx(md)))
    assert tp.broken is True
    assert props == []  # no NEW entry on a broken pair


@pytest.mark.asyncio
async def test_sound_pair_not_flagged_broken():
    s = PairsStatArbStrategy(config=PairsStatArbConfig())
    tp = TrackedPair(
        y_symbol="AAA", x_symbol="BBB", p_value=0.01,
        hedge_ratio_seed=1.0, kf=_kf(spread_var=1.0),
        scan_spread_var=1.0,
    )
    from collections import deque

    tp.spread_win = deque([1.0, -1.0] * 30, maxlen=60)
    s._tracked = {("AAA", "BBB"): tp}
    # spread = 100.5 - 100 = 0.5 → z = 0.5σ; variance stays near baseline.
    md = _PairMD({"AAA": 100.5, "BBB": 100.0})
    await _collect(s.emit_proposals(_pairs_ctx(md)))
    assert tp.broken is False


# ─────────────────────── PAIRS half-life hold ───────────────────────


def _entry_ctx():
    return SimpleNamespace(
        tenant_id="default", now=datetime(2026, 6, 30, 15, 0, tzinfo=UTC),
    )


def _entry_pair(half_life_days: float) -> TrackedPair:
    # P.97 A1 — entries now read the rolling-window frame (`last_win_sd` is
    # the replay-parity `w_sd > 0` guard + the bracket stdev source), not
    # the Kalman's lifetime-Welford variance.
    return TrackedPair(
        y_symbol="AAA", x_symbol="BBB", p_value=0.01, hedge_ratio_seed=1.0,
        kf=_kf(spread_var=1.0), half_life_days=half_life_days, last_z=3.0,
        last_win_mean=0.0, last_win_sd=1.0,
    )


def test_half_life_tightens_max_hold():
    s = PairsStatArbStrategy(config=PairsStatArbConfig())  # cap=10, mult=2, floor=2
    tp = _entry_pair(half_life_days=2.0)
    p = s._check_entry(tp, _entry_ctx(), y_close=100.0, x_close=100.0)
    assert p is not None
    # 2× half-life = 4 days < the 10-day cap → 4-day hold.
    assert p.bracket.max_hold_seconds == 4 * 24 * 3600


def test_half_life_never_exceeds_cap():
    s = PairsStatArbStrategy(config=PairsStatArbConfig())
    tp = _entry_pair(half_life_days=20.0)  # 2× = 40 days, far past the cap
    p = s._check_entry(tp, _entry_ctx(), y_close=100.0, x_close=100.0)
    assert p.bracket.max_hold_seconds == 10 * 24 * 3600  # clamped to the cap


def test_half_life_floor_and_unknown():
    s = PairsStatArbStrategy(config=PairsStatArbConfig())
    # A very fast pair floors at min_hold_days (2).
    fast = s._check_entry(_entry_pair(0.5), _entry_ctx(), y_close=100.0, x_close=100.0)
    assert fast.bracket.max_hold_seconds == 2 * 24 * 3600
    # No usable half-life → fall back to the existing cap.
    unknown = s._check_entry(_entry_pair(0.0), _entry_ctx(), y_close=100.0, x_close=100.0)
    assert unknown.bracket.max_hold_seconds == 10 * 24 * 3600


# ─────────────────────── ORB craft ───────────────────────


@dataclass
class _Bar:
    symbol: str
    ts: datetime
    open: float = 100.0
    high: float = 100.0
    low: float = 100.0
    close: float = 100.0
    volume: float = 1000.0


@dataclass
class _StubMD:
    bars: dict[str, _Bar] = field(default_factory=dict)
    atrs: dict[str, float] = field(default_factory=dict)
    spreads: dict[str, float] = field(default_factory=dict)
    vol_bars: dict[str, list[_Bar]] = field(default_factory=dict)

    def last_bar(self, symbol: str):
        return self.bars.get(symbol)

    def atr(self, symbol: str):
        return self.atrs.get(symbol)

    # P.97 A2 — the range/ATR gate now reads the DAILY ATR (the cited
    # Zarattini & Aziz unit). Synthesize daily bars whose True Range is
    # exactly the fixture's `atrs` value so every test keeps meaning
    # "ATR = X".
    def daily_bars_cached(self, symbol: str, n: int = 2):
        from datetime import UTC, datetime, timedelta
        from types import SimpleNamespace

        a = self.atrs.get(symbol)
        if a is None:
            return []
        # P.97 review [10] — prior-day-dated bars survive the today-drop.
        base = datetime(2020, 1, 1, tzinfo=UTC)
        return [
            SimpleNamespace(
                high=100.0 + a / 2.0,
                low=100.0 - a / 2.0,
                close=100.0,
                ts=base + timedelta(days=i),
            )
            for i in range(n)
        ]

    def median_spread_bps(self, symbol: str):
        return self.spreads.get(symbol)

    def recent_bars(self, symbol: str, n: int = 2):
        return self.vol_bars.get(symbol, [])

    async def update_subscriptions(self, symbols):
        return None


def _orb_ctx(*, now_et: datetime, md: _StubMD, regime: str = "UNKNOWN"):
    return SimpleNamespace(
        tenant_id="default", now=now_et.astimezone(UTC), equity=10_000.0,
        open_positions={}, regime=regime, market_data=md,
        anthropic=None, finnhub=None,
    )


def _at(hour: int, minute: int) -> datetime:
    return datetime(2026, 5, 26, hour, minute, tzinfo=ET)  # a Tuesday


async def _seed_or(s, md, *, high: float, low: float, atr: float):
    md.atrs["AAPL"] = atr
    md.bars["AAPL"] = _Bar(symbol="AAPL", ts=_at(9, 35), high=high, low=low, close=(high + low) / 2)
    await _collect(s.emit_proposals(_orb_ctx(now_et=_at(9, 45), md=md)))


@pytest.mark.asyncio
async def test_orb_low_volume_breakout_skipped():
    md = _StubMD()
    s = ORBBreakoutStrategy(universe=["AAPL"])
    await _seed_or(s, md, high=152.0, low=148.0, atr=2.0)
    # Trailing median volume 1000; breakout bar volume only 100 (< 0.8×1000).
    md.vol_bars["AAPL"] = [_Bar(symbol="AAPL", ts=_at(9, 40), volume=1000.0) for _ in range(10)]
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(10, 5), high=153.0, low=151.5, close=152.8, volume=100.0,
    )
    props = await _collect(s.emit_proposals(_orb_ctx(now_et=_at(10, 6), md=md)))
    assert props == []  # unconfirmed by volume


@pytest.mark.asyncio
async def test_orb_high_volume_breakout_emits():
    md = _StubMD()
    s = ORBBreakoutStrategy(universe=["AAPL"])
    await _seed_or(s, md, high=152.0, low=148.0, atr=2.0)
    md.vol_bars["AAPL"] = [_Bar(symbol="AAPL", ts=_at(9, 40), volume=1000.0) for _ in range(10)]
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(10, 5), high=153.0, low=151.5, close=152.8, volume=1500.0,
    )
    props = await _collect(s.emit_proposals(_orb_ctx(now_et=_at(10, 6), md=md)))
    assert len(props) == 1 and props[0].side == "BUY"


@pytest.mark.asyncio
async def test_orb_marginal_poke_skipped_by_strength():
    md = _StubMD()  # no vol_bars → volume gate fail-opens, isolating strength
    s = ORBBreakoutStrategy(universe=["AAPL"])
    await _seed_or(s, md, high=152.0, low=148.0, atr=2.0)  # range width 4.0
    # Close clears the high by only 0.1 → strength 0.025 < 0.05 floor.
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(10, 5), high=152.2, low=151.9, close=152.1, volume=1500.0,
    )
    props = await _collect(s.emit_proposals(_orb_ctx(now_et=_at(10, 6), md=md)))
    assert props == []


@pytest.mark.asyncio
async def test_orb_dead_flat_open_skipped():
    md = _StubMD()
    s = ORBBreakoutStrategy(universe=["AAPL"])
    # OR width 0.1 on a ~$100 name → 0.1% of price < the 0.2% floor; atr small
    # enough that the ATR-relative gate still passes (so flat_open is what bites).
    await _seed_or(s, md, high=100.1, low=100.0, atr=0.2)
    md.bars["AAPL"] = _Bar(
        symbol="AAPL", ts=_at(10, 5), high=100.3, low=100.1, close=100.25, volume=1500.0,
    )
    props = await _collect(s.emit_proposals(_orb_ctx(now_et=_at(10, 6), md=md)))
    assert props == []
