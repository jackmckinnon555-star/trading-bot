"""P.97 A1 — the PAIRS live z fix.

The live z-score was structurally pinned at −0.00: the 5-second tick fed
the SAME 5-minute bar to the Kalman ~60× (×2 engines), so the filter
fitted the last bar exactly and the innovation collapsed; the denominator
was the lifetime-Welford POST-update residual (the wrong statistic P.70
fixed in the replay only). Entries were unreachable — the roster's best
performer entered nothing after Jul 6.

These tests pin the fix's three legs against the REAL strategy loop:
  1. the Kalman steps only on a genuine NEW bar (ts-gated);
  2. the hedge is FROZEN while a position is open;
  3. the in-position revert exit is scored in the FROZEN entry frame.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.modules.signals.factors.kalman_hedge import KalmanHedge
from app.modules.strategies.pairs_stat_arb import (
    PairsStatArbConfig,
    PairsStatArbStrategy,
    TrackedPair,
)


@dataclass
class _Bar:
    close: float
    ts: object


class _MD:
    """Serves a settable (close, ts) per symbol; recent_bars empty."""

    def __init__(self, closes: dict[str, tuple[float, object]]):
        self.closes = dict(closes)

    def last_bar(self, symbol: str):
        v = self.closes.get(symbol)
        return _Bar(close=v[0], ts=v[1]) if v is not None else None

    def recent_bars(self, symbol: str, n: int):
        return []


def _ctx(md, now=None):
    return SimpleNamespace(
        tenant_id="default",
        now=now or datetime(2026, 9, 1, 15, 0, tzinfo=UTC),
        regime="BULL",
        market_data=md,
        audit_logger=None,
    )


def _pair(*, win=None) -> TrackedPair:
    kf = KalmanHedge()
    kf.alpha, kf.beta = 0.0, 1.0
    kf.spread_mean, kf.spread_var, kf.n_seen = 0.0, 1.0, 30
    tp = TrackedPair(
        y_symbol="AAA", x_symbol="BBB", p_value=0.01,
        hedge_ratio_seed=1.0, kf=kf, scan_spread_var=1.0,
    )
    if win is not None:
        tp.spread_win = deque(win, maxlen=60)
    return tp


async def _drain(it):
    return [p async for p in it]


@pytest.mark.asyncio
async def test_unchanged_bar_ticks_do_not_update_the_filter():
    """The 5s-cadence bug pin: re-serving the SAME bar must not step the
    Kalman, append to the window, or move z."""
    s = PairsStatArbStrategy(config=PairsStatArbConfig())
    tp = _pair(win=[1.0, -1.0] * 30)
    s._tracked = {("AAA", "BBB"): tp}
    md = _MD({"AAA": (101.0, "t1"), "BBB": (100.0, "t1")})

    await _drain(s.emit_proposals(_ctx(md)))
    beta1, n1 = tp.kf.beta, tp.kf.n_seen
    z1, win_len1 = tp.last_z, len(tp.spread_win)

    # Same bar re-served ~60 more ticks.
    for _ in range(60):
        await _drain(s.emit_proposals(_ctx(md)))
    assert tp.kf.beta == beta1
    assert tp.kf.n_seen == n1
    assert tp.last_z == z1
    assert len(tp.spread_win) == win_len1


@pytest.mark.asyncio
async def test_z_survives_repeated_ticks_on_a_diverging_pair():
    """Feed genuinely NEW bars with a widening spread: z must GROW (the
    pre-fix filter absorbed the divergence and pinned z at ~0)."""
    s = PairsStatArbStrategy(config=PairsStatArbConfig())
    tp = _pair(win=[0.5, -0.5] * 30)  # pstdev 0.5
    s._tracked = {("AAA", "BBB"): tp}

    z_seen = []
    # A drift, then a sharp one-bar dislocation — the setup the strategy
    # exists to catch.
    for i, y in enumerate([100.5, 101.0, 101.5, 104.0]):
        md = _MD({"AAA": (y, f"t{i}"), "BBB": (100.0, f"t{i}")})
        await _drain(s.emit_proposals(_ctx(md)))
        z_seen.append(abs(tp.last_z))
    # The pre-fix z was pinned at ±0.00 for the life of the process; the
    # fixed statistic responds to every genuinely new bar, and a sharp
    # dislocation reads as a multi-sigma z. (The Kalman legitimately
    # tracks part of a SLOW drift while flat — replay parity.)
    assert all(z > 0.0 for z in z_seen)
    assert z_seen[-1] > 1.5


@pytest.mark.asyncio
async def test_hedge_frozen_while_position_open():
    """Replay parity: no kf.update() while open_position — re-fitting β
    under the position absorbs the divergence the trade is exposed to."""
    s = PairsStatArbStrategy(config=PairsStatArbConfig())
    tp = _pair(win=[1.0, -1.0] * 30)
    s._tracked = {("AAA", "BBB"): tp}

    # Bar 1: spread 3.0 → z = 3 ≥ entry 2.0 → enters (and freezes).
    md = _MD({"AAA": (103.0, "t1"), "BBB": (100.0, "t1")})
    props = await _drain(s.emit_proposals(_ctx(md)))
    assert len(props) == 1 and tp.open_position is True
    beta_at_entry, n_at_entry = tp.kf.beta, tp.kf.n_seen

    # Bars 2-4: NEW bars while the position is open → β must not move.
    for i, y in enumerate([104.0, 105.0, 106.0], start=2):
        md = _MD({"AAA": (y, f"t{i}"), "BBB": (100.0, f"t{i}")})
        await _drain(s.emit_proposals(_ctx(md)))
    assert tp.kf.beta == beta_at_entry
    assert tp.kf.n_seen == n_at_entry


@pytest.mark.asyncio
async def test_exit_scored_in_frozen_entry_frame():
    """The revert exit compares the CURRENT spread against the mean/sigma
    captured at entry — a spread back at the entry-frame mean closes the
    position; while still stretched, it holds."""
    s = PairsStatArbStrategy(config=PairsStatArbConfig())
    tp = _pair(win=[1.0, -1.0] * 30)  # mean 0, pstdev 1
    # Inject an OPEN position with a known frozen frame (β=1, α=0,
    # entry_mean=0, entry_sigma=1) so the exit math is pinned exactly,
    # independent of the entry bar's own Kalman step.
    tp.open_position = True
    tp.open_direction = "SHORT_Y"
    tp.open_z_at_entry = 3.0
    tp.opened_at = datetime(2026, 9, 1, 14, 0, tzinfo=UTC)
    tp.entry_mean = 0.0
    tp.entry_sigma = 1.0
    s._tracked = {("AAA", "BBB"): tp}

    # Still stretched (spread 2.0 → z_x = 2 > exit_z 0) → holds.
    md = _MD({"AAA": (102.0, "t2"), "BBB": (100.0, "t2")})
    await _drain(s.emit_proposals(_ctx(md)))
    assert tp.open_position is True
    # The frozen hedge must not have moved while open.
    assert tp.kf.beta == pytest.approx(1.0)

    # Reverted to the entry-frame mean (spread 0 → z_x = 0 ≤ exit_z) →
    # marked closed (the bracket owns the actual order exit).
    md = _MD({"AAA": (100.0, "t3"), "BBB": (100.0, "t3")})
    await _drain(s.emit_proposals(_ctx(md)))
    assert tp.open_position is False


# ═════════════ P.97 post-review pins ([1] [2] [3] of the P.97 gate) ═════════════


@pytest.mark.asyncio
async def test_misaligned_leg_timestamps_are_not_a_pair_bar():
    """Review [2] — a pair-bar exists only when BOTH legs carry the SAME
    bucket timestamp. A staggered arrival (y's new bar landing before
    x's) must append nothing and step nothing."""
    # 58 items — below the deque's maxlen so an append is observable.
    tp = _pair(win=[0.1, -0.1] * 29)
    s = PairsStatArbStrategy.__new__(PairsStatArbStrategy)
    s.config = PairsStatArbConfig()
    s.sleeve_pct = s.config.sleeve_pct
    s._tracked = {("AAA", "BBB"): tp}
    s._consecutive_losers = 0
    s._auto_disabled = False
    s._last_scan_at = None
    s.last_emit_at = None
    s.n_emitted = 0
    s.n_open = 0
    s.errors_24h = 0

    md = _MD({"AAA": (101.0, "t1"), "BBB": (100.0, "t0")})  # y ahead of x
    n_before = tp.kf.n_seen
    win_before = list(tp.spread_win)
    await _drain(s.emit_proposals(_ctx(md)))

    assert list(tp.spread_win) == win_before, "misaligned bar appended"
    assert tp.kf.n_seen == n_before, "misaligned bar stepped the Kalman"
    assert tp.last_bar_key is None

    # Once x catches up (aligned t1/t1) the pair-bar processes normally.
    md.closes["BBB"] = (100.0, "t1")
    await _drain(s.emit_proposals(_ctx(md)))
    assert len(tp.spread_win) == len(win_before) + 1
    assert tp.last_bar_key == ("t1", "t1")


@pytest.mark.asyncio
async def test_scan_carries_open_position_pairs():
    """Review [1] — the weekly re-scan must never replace a TrackedPair
    whose position is OPEN (that would zero the frozen frame and let a
    duplicate entry stack on a live position)."""
    from app.modules.universe_optimizer.russell_2000 import (
        Russell2000Universe,
    )

    s = PairsStatArbStrategy(universe=Russell2000Universe.demo_universe())
    tp = _pair()
    tp.open_position = True
    tp.open_direction = "LONG_Y"
    s._tracked = {("AAA", "BBB"): tp}

    # A scan with no usable closes keeps zero NEW pairs...
    kept = s.scan(closes_by_symbol={})
    # ...but the open pair SURVIVES, same object, frame intact.
    assert s._tracked.get(("AAA", "BBB")) is tp
    assert tp.open_position is True
    assert any(k is tp for k in kept)


@pytest.mark.asyncio
async def test_phantom_open_clears_when_book_is_empty_after_grace():
    """Review [3] — an open_position flag with no matching book position
    well past the emit->fill window is a phantom (vetoed / never filled /
    bracket-closed): it must clear so the pair can trade again."""
    from datetime import timedelta

    tp = _pair(win=[0.1, -0.1] * 30)
    now = datetime(2026, 9, 1, 15, 0, tzinfo=UTC)
    tp.open_position = True
    tp.open_direction = "LONG_Y"
    tp.opened_at = now - timedelta(hours=2)  # far past the 10-min grace
    tp.entry_mean, tp.entry_sigma = 0.0, 1.0

    s = PairsStatArbStrategy.__new__(PairsStatArbStrategy)
    s.config = PairsStatArbConfig()
    s.sleeve_pct = s.config.sleeve_pct
    s._tracked = {("AAA", "BBB"): tp}
    s._consecutive_losers = 0
    s._auto_disabled = False
    s._last_scan_at = None
    s.last_emit_at = None
    s.n_emitted = 0
    s.n_open = 0
    s.errors_24h = 0

    md = _MD({"AAA": (100.0, "t1"), "BBB": (100.0, "t1")})
    ctx = _ctx(md, now=now)
    ctx.open_positions = {}  # the real book holds neither leg
    await _drain(s.emit_proposals(ctx))
    assert tp.open_position is False

    # Fresh emit (just opened): the grace protects the emit->fill window.
    tp.open_position = True
    tp.opened_at = now  # age 0
    await _drain(s.emit_proposals(ctx))
    assert tp.open_position is True
