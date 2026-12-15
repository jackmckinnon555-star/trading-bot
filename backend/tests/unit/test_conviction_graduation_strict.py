"""P.69 — strict conviction graduation bar.

The operator's account lost money because SMALL_CAP_RUNNER auto-graduated to real
capital on a NOISE record (n=28, expectancy +$0.52, per-trade Sharpe 0.007, t 0.04)
and immediately took a losing position. The old bar was `n>=20 AND exp>0 AND
sharpe>=0` — which any barely-positive mean clears.

The new bar requires a real signal-to-noise edge: a per-trade Sharpe floor
(GRAD_SHARPE_MIN=0.10) AND a significance floor (t-stat >= GRAD_T_MIN=0.5), and
demotes a proven strategy whose Sharpe decays below DEMOTE_SHARPE_MIN=0.05 even if
its mean stays barely positive.

The synthetic records below reproduce the operator's ACTUAL strategy shapes:
  noise (SMALL_CAP):  [71, -70]*14  -> mean 0.5, sd 70.5, Sharpe 0.007, t 0.04
  edge  (PAIRS):      [112, -62]*14 -> mean 25,  sd 87,   Sharpe 0.287, t 1.52
  edge  (ORB):        [67.5, -47.5]*16 -> mean 10, sd 57.5, Sharpe ~0.17, t ~0.97
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.modules.strategies.conviction_gate import (
    ConvictionEvaluator,
    ConvictionGate,
    _t_stat,
    conviction_stats,
)

NOISE = [71.0, -70.0] * 14          # n=28, Sharpe ~0.007 (SMALL_CAP_RUNNER)
PAIRS = [112.0, -62.0] * 14         # n=28, Sharpe ~0.287 (PAIRS_STAT_ARB)
ORB = [67.5, -47.5] * 16            # n=32, Sharpe ~0.17  (ORB_BREAKOUT)


class _FakeBaselineRepo:
    def __init__(self, pnls_by_sid):
        self.pnls_by_sid = pnls_by_sid

    async def list_for_strategy(self, sid, *, tenant_id="default", limit=2000):
        return [
            SimpleNamespace(status="CLOSED", pnl=p)
            for p in self.pnls_by_sid.get(sid, [])
        ]


class _FakeResult:
    def scalars(self):
        return self

    def all(self):
        return []


class _FakeSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def execute(self, stmt):
        return _FakeResult()


class _FakeDB:
    def session(self):
        return _FakeSession()


def _ev(gate, baseline):
    return ConvictionEvaluator(
        gate=gate, db=_FakeDB(), baseline_repo=_FakeBaselineRepo(baseline)
    )


def test_synthetic_records_match_the_real_strategy_shapes():
    # Guards the calibration: these fixtures must reproduce the live records the
    # bar was tuned against, or the thresholds below would be meaningless.
    _, exp_n, sh_n = conviction_stats(NOISE)
    assert exp_n == pytest.approx(0.5, abs=0.01) and sh_n == pytest.approx(0.007, abs=0.002)
    assert _t_stat(len(NOISE), sh_n) == pytest.approx(0.04, abs=0.02)
    _, exp_p, sh_p = conviction_stats(PAIRS)
    assert exp_p == pytest.approx(25.0, abs=0.5) and sh_p == pytest.approx(0.287, abs=0.01)
    assert _t_stat(len(PAIRS), sh_p) == pytest.approx(1.52, abs=0.05)


@pytest.mark.asyncio
async def test_noise_record_does_not_graduate():
    """The SMALL_CAP_RUNNER bug: a +$0.52 / Sharpe-0.007 record must NOT promote
    a strategy to real capital."""
    g = ConvictionGate(mode="PAPER")
    ev = _ev(g, {"SMALL_CAP_RUNNER": list(NOISE)})
    out = await ev._evaluate_one("SMALL_CAP_RUNNER", [])
    assert out == "OBSERVING"
    assert "SMALL_CAP_RUNNER" not in g.proven


@pytest.mark.asyncio
async def test_real_edge_graduates():
    """A PAIRS-shaped record (Sharpe 0.287, t 1.52) clears the strict bar."""
    g = ConvictionGate(mode="PAPER")
    g.proven.discard("PAIRS_STAT_ARB")  # force the OBSERVING->PROVEN path
    ev = _ev(g, {"PAIRS_STAT_ARB": list(PAIRS)})
    out = await ev._evaluate_one("PAIRS_STAT_ARB", [])
    assert out == "PROVEN"


@pytest.mark.asyncio
async def test_proven_demotes_when_sharpe_decays_to_noise():
    """A proven strategy whose record is noise-level (barely-positive mean,
    Sharpe < 0.05) demotes — the old bar kept it because expectancy>0."""
    g = ConvictionGate(mode="PAPER")
    g.proven.add("SMALL_CAP_RUNNER")
    ev = _ev(g, {"SMALL_CAP_RUNNER": list(NOISE)})
    out = await ev._evaluate_one("SMALL_CAP_RUNNER", [])
    assert out == "OBSERVING"
    assert "SMALL_CAP_RUNNER" not in g.proven


@pytest.mark.asyncio
async def test_pairs_and_orb_seed_records_stay_proven():
    """The two seeded strategies keep their PROVEN status on their real records
    (the bar must not stand down the only working strategies)."""
    g = ConvictionGate(mode="PAPER")  # PAIRS+ORB seeded proven
    ev = _ev(g, {"PAIRS_STAT_ARB": list(PAIRS), "ORB_BREAKOUT": list(ORB)})
    assert await ev._evaluate_one("PAIRS_STAT_ARB", []) == "PROVEN"
    assert await ev._evaluate_one("ORB_BREAKOUT", []) == "PROVEN"
    assert {"PAIRS_STAT_ARB", "ORB_BREAKOUT"} <= g.proven


@pytest.mark.asyncio
async def test_baseline_only_noise_cannot_graduate_even_at_high_count():
    """A long but noise-level baseline record (no real fills) still fails — the
    bar is about edge significance, not raw sample count."""
    g = ConvictionGate(mode="PAPER")
    ev = _ev(g, {"DONCHIAN_SWING": list(NOISE) * 3})  # n=84 but Sharpe ~0.007
    out = await ev._evaluate_one("DONCHIAN_SWING", [])
    assert out == "OBSERVING"


@pytest.mark.asyncio
async def test_fast_stand_down_on_a_clearly_losing_recent_window():
    """P.69 C — a proven strategy whose last ~10 trades are clearly losing
    (significant negative t) stands down FAST, before the full 25-trade window
    flips negative — even though its all-time record is still positive."""
    g = ConvictionGate(mode="PAPER")
    g.proven.add("ORB_BREAKOUT")
    # most-recent-first: 10 clearly-losing recent trades, then 20 old winners.
    recent_losers = [-30.0, -10.0] * 5          # mean -20, sd 10 -> t ~ -6.3
    old_winners = [30.0] * 20
    ev = _ev(g, {"ORB_BREAKOUT": recent_losers + old_winners})
    out = await ev._evaluate_one("ORB_BREAKOUT", [])
    assert out == "OBSERVING"  # stood down on the recent bleed
    assert "ORB_BREAKOUT" not in g.proven


@pytest.mark.asyncio
async def test_fast_stand_down_ignores_noise_recent_window():
    """A noisy-but-not-clearly-losing recent window does NOT flap a proven
    strategy out (significance guard)."""
    g = ConvictionGate(mode="PAPER")
    g.proven.add("PAIRS_STAT_ARB")
    recent_noise = [10.0, -11.0] * 5            # mean -0.5, t ~ -0.15 (not <= -1)
    ev = _ev(g, {"PAIRS_STAT_ARB": recent_noise + [40.0] * 20})
    out = await ev._evaluate_one("PAIRS_STAT_ARB", [])
    assert out == "PROVEN"  # not a clear bleed -> stays


@pytest.mark.asyncio
async def test_thresholds_are_overridable():
    """Lowering the floors via the evaluator fields re-admits the noise record
    (proves the bar is the floors, not an unrelated gate)."""
    g = ConvictionGate(mode="PAPER")
    ev = _ev(g, {"SMALL_CAP_RUNNER": list(NOISE)})
    ev.grad_sharpe_min = 0.0
    ev.grad_t_min = 0.0
    assert await ev._evaluate_one("SMALL_CAP_RUNNER", []) == "PROVEN"
