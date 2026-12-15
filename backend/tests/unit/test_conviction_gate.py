"""P.61 — conviction gate: only PROVEN strategies place primary capital.

Pins the core behavior: is_proven (non-scored + LIVE bypass, proven membership),
seed/hydrate, conviction_stats, and the evaluator's graduate / demote /
primary-over-baseline-weighting / persistence.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.modules.strategies.conviction_gate import (
    CONVICTION_SEED_PROVEN,
    ConvictionEvaluator,
    ConvictionGate,
    conviction_stats,
)


# ───────────────────────── pure helpers ─────────────────────────


def test_conviction_stats_empty_and_small():
    assert conviction_stats([]) == (0, 0.0, 0.0)
    n, exp, sharpe = conviction_stats([5.0, 5.0])  # <5 → sharpe 0
    assert n == 2 and exp == pytest.approx(5.0) and sharpe == 0.0


def test_conviction_stats_positive_and_negative():
    n, exp, sharpe = conviction_stats([10, 10, 10, 10, 10])
    assert n == 5 and exp == pytest.approx(10.0) and sharpe == 0.0  # zero stdev
    _, exp2, sh2 = conviction_stats([-1, -2, -3, -4, -5])
    assert exp2 < 0 and sh2 < 0


# ───────────────────────── gate semantics ─────────────────────────


def test_seed_proven_includes_pairs_and_orb():
    g = ConvictionGate(mode="PAPER")
    assert g.is_proven("PAIRS_STAT_ARB")
    assert g.is_proven("ORB_BREAKOUT")
    assert not g.is_proven("RSI2_REVERSION")  # unproven → gated
    assert g.status_for("PAIRS_STAT_ARB") == "PROVEN"
    assert g.status_for("RSI2_REVERSION") == "OBSERVING"


def test_non_scored_and_live_bypass():
    g = ConvictionGate(mode="PAPER")
    assert g.is_proven("MOMENTUM_DEMO")  # non-scored heartbeat not gated
    assert g.is_proven("HELLO_WORLD")
    live = ConvictionGate(mode="LIVE")
    assert live.is_proven("RSI2_REVERSION")  # LIVE governed by PromotionGate
    assert live.status_for("RSI2_REVERSION") == "LIVE_GATED"


def test_hydrate_keeps_seed_on_empty_restores_on_list():
    g = ConvictionGate(mode="PAPER")
    g.hydrate(None)
    assert g.proven == set(CONVICTION_SEED_PROVEN)  # empty/None → keep seed
    g.hydrate([])
    assert g.proven == set(CONVICTION_SEED_PROVEN)  # empty list → keep seed
    g.hydrate(["DONCHIAN_SWING"])
    assert g.proven == {"DONCHIAN_SWING"}
    assert sorted(g.to_state()) == ["DONCHIAN_SWING"]


# ───────────────────────── evaluator ─────────────────────────


class _FakeBaselineRepo:
    def __init__(self, pnls_by_sid):
        self.pnls_by_sid = pnls_by_sid

    async def list_for_strategy(self, sid, *, tenant_id="default", limit=2000):
        # most-recent-first, like the real repo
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


class _FakeState:
    def __init__(self):
        self.store = {}

    async def set(self, k, v):
        self.store[k] = v

    async def get(self, k):
        return self.store.get(k)


def _evaluator(gate, baseline):
    return ConvictionEvaluator(
        gate=gate, db=_FakeDB(), baseline_repo=_FakeBaselineRepo(baseline),
        engine_state_repo=_FakeState(),
    )


@pytest.mark.asyncio
async def test_observing_strategy_graduates_on_positive_record():
    g = ConvictionGate(mode="PAPER")  # RSI2 starts OBSERVING
    # P.69 — a real positive edge (Sharpe well above the 0.10 floor). [3.0]*25
    # is a degenerate zero-variance record (Sharpe 0 by convention) and now
    # correctly fails the strict bar; a real edge has variance.
    ev = _evaluator(g, {"RSI2_REVERSION": [5.0, 3.0] * 13})  # 26, mean 4, Sharpe 4
    out = await ev._evaluate_one("RSI2_REVERSION", [])
    assert out == "PROVEN"
    assert "RSI2_REVERSION" in g.proven


@pytest.mark.asyncio
async def test_observing_strategy_stays_observing_on_negative():
    g = ConvictionGate(mode="PAPER")
    ev = _evaluator(g, {"DONCHIAN_SWING": [-4.0] * 25})
    out = await ev._evaluate_one("DONCHIAN_SWING", [])
    assert out == "OBSERVING"
    assert "DONCHIAN_SWING" not in g.proven


@pytest.mark.asyncio
async def test_observing_strategy_needs_minimum_sample():
    g = ConvictionGate(mode="PAPER")
    ev = _evaluator(g, {"RSI2_REVERSION": [3.0] * 10})  # only 10 < 20
    out = await ev._evaluate_one("RSI2_REVERSION", [])
    assert out == "OBSERVING"  # positive but not enough sample


@pytest.mark.asyncio
async def test_proven_strategy_demotes_when_primary_turns_negative():
    g = ConvictionGate(mode="PAPER")
    g.proven.add("ORB_BREAKOUT")  # already proven
    ev = _evaluator(g, {"ORB_BREAKOUT": [50.0] * 30})  # rosy baseline
    # 25 REAL primary fills that are negative → judged on primary (ground truth)
    out = await ev._evaluate_one("ORB_BREAKOUT", [-5.0] * 25)
    assert out == "OBSERVING"  # real fills override the rosy baseline
    assert "ORB_BREAKOUT" not in g.proven


@pytest.mark.asyncio
async def test_proven_strategy_stays_on_positive_primary():
    g = ConvictionGate(mode="PAPER")
    g.proven.add("PAIRS_STAT_ARB")
    ev = _evaluator(g, {"PAIRS_STAT_ARB": []})
    out = await ev._evaluate_one("PAIRS_STAT_ARB", [4.0, 6.0, 5.0] * 9)  # 27 +ve
    assert out == "PROVEN"
    assert "PAIRS_STAT_ARB" in g.proven


@pytest.mark.asyncio
async def test_run_once_persists_proven_set():
    g = ConvictionGate(mode="PAPER")
    state = _FakeState()
    ev = ConvictionEvaluator(
        gate=g, db=_FakeDB(),
        baseline_repo=_FakeBaselineRepo({"RSI2_REVERSION": [5.0, 3.0] * 13}),
        engine_state_repo=state,
    )
    res = await ev.run_once(["RSI2_REVERSION", "PAIRS_STAT_ARB", "ORB_BREAKOUT"])
    assert res["RSI2_REVERSION"] == "PROVEN"
    stored = state.store.get("conviction_proven_ids")
    assert stored is not None and "RSI2_REVERSION" in stored
    # snapshot populated for the API
    assert g.snapshot["RSI2_REVERSION"]["n"] == 26


class _GroupedBaselineRepo:
    """P.62 — a repo with the grouped fetch; counts the calls to prove the
    evaluator does ONE baseline query per run (not one per strategy)."""

    def __init__(self, pnls_by_sid):
        self.pnls_by_sid = pnls_by_sid
        self.grouped_calls = 0
        self.per_strategy_calls = 0

    async def closed_pnls_by_strategy(self, *, tenant_id="default", since=None):
        self.grouped_calls += 1
        return {k: list(v) for k, v in self.pnls_by_sid.items()}

    async def list_for_strategy(self, sid, *, tenant_id="default", limit=2000):
        self.per_strategy_calls += 1  # must NOT be hit when grouped exists
        return []


@pytest.mark.asyncio
async def test_run_once_uses_one_grouped_baseline_query():
    g = ConvictionGate(mode="PAPER")
    repo = _GroupedBaselineRepo({"RSI2_REVERSION": [5.0, 3.0] * 13})  # real edge
    ev = ConvictionEvaluator(
        gate=g, db=_FakeDB(), baseline_repo=repo, engine_state_repo=_FakeState(),
    )
    res = await ev.run_once(["RSI2_REVERSION", "DONCHIAN_SWING", "PAIRS_STAT_ARB"])
    assert res["RSI2_REVERSION"] == "PROVEN"
    assert repo.grouped_calls == 1        # ONE grouped query for the whole run
    assert repo.per_strategy_calls == 0   # the per-strategy fan-out is gone
    # The cache is cleared after the run (no leak to a later direct call).
    assert ev._baseline_cache is None


@pytest.mark.asyncio
async def test_snapshot_records_the_primary_fill_count():
    """P.97 post-ship audit (round 2) — the reallocator scales each segment
    of a 'combined' series to the equity it was sized against; it needs to
    know how many of the pnls are PRIMARY fills."""
    g = ConvictionGate(mode="PAPER")
    ev = _evaluator(g, {"PAIRS_STAT_ARB": [1.0] * 20})
    await ev._evaluate_one("PAIRS_STAT_ARB", [4.0] * 5)
    snap = g.snapshot["PAIRS_STAT_ARB"]
    assert snap["source"] == "combined"
    assert snap["n_primary"] == 5
