"""P.90 Batch 4 (B6) — conviction gate: probation sizing, closed demote
band, PAPER/LIVE-only evidence, retired-id pruning.

Pins:
  * `risk_multiplier_for` — a seed-UNLOCKED strategy (holds capital, bar not
    met) trades at 0.25x until its judged record reaches n>=12; genuinely
    PROVEN records and every non-applicable case return 1.0.
  * DEMOTE_SHARPE_MIN 0.05 -> 0.09 — the [0.05, 0.10) zombie band (couldn't
    demote, couldn't re-earn) now demotes.
  * `_primary_pnls` filters evidence to source IN (PAPER, LIVE) — DEMO's
    virtual fills can no longer grade a real-capital strategy.
  * `run_once(known_ids=...)` prunes RETIRED ids from the proven set while
    leaving merely-blocked ids (present in known_ids) untouched.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.modules.strategies.conviction_gate import (
    PROBATION_MIN_N,
    PROBATION_RISK_MULT,
    ConvictionEvaluator,
    ConvictionGate,
)


class _FakeBaselineRepo:
    def __init__(self, pnls_by_sid=None):
        self.pnls_by_sid = pnls_by_sid or {}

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
    def __init__(self, capture=None):
        self._capture = capture

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def execute(self, stmt):
        if self._capture is not None:
            self._capture.append(stmt)
        return _FakeResult()


class _FakeDB:
    def __init__(self, capture=None):
        self._capture = capture

    def session(self):
        return _FakeSession(self._capture)


class _FakeState:
    def __init__(self):
        self.store = {}

    async def set(self, k, v):
        self.store[k] = v

    async def get(self, k):
        return self.store.get(k)


# ── probation sizing (risk_multiplier_for) ───────────────────────────────


def test_probation_defaults():
    assert PROBATION_MIN_N == 12
    assert PROBATION_RISK_MULT == 0.25


def test_probation_for_seed_unlocked_thin_record():
    g = ConvictionGate(mode="PAPER", proven={"RSI2_REVERSION"})
    g.snapshot["RSI2_REVERSION"] = {"n": 3, "meets_bar": False}
    assert g.risk_multiplier_for("RSI2_REVERSION") == PROBATION_RISK_MULT


def test_no_probation_once_sample_is_demotable():
    # n >= 12 — the demote machinery can now judge it; full size.
    g = ConvictionGate(mode="PAPER", proven={"RSI2_REVERSION"})
    g.snapshot["RSI2_REVERSION"] = {"n": 15, "meets_bar": False}
    assert g.risk_multiplier_for("RSI2_REVERSION") == 1.0


def test_no_probation_when_bar_genuinely_met():
    g = ConvictionGate(mode="PAPER", proven={"PAIRS_STAT_ARB"})
    g.snapshot["PAIRS_STAT_ARB"] = {"n": 8, "meets_bar": True}
    assert g.risk_multiplier_for("PAIRS_STAT_ARB") == 1.0


def test_no_probation_before_first_eval():
    # Boot grace — no snapshot yet; the first eval lands within minutes.
    g = ConvictionGate(mode="PAPER", proven={"PAIRS_STAT_ARB"})
    assert g.risk_multiplier_for("PAIRS_STAT_ARB") == 1.0


def test_no_probation_for_unproven_nonscored_or_live():
    g = ConvictionGate(mode="PAPER", proven=set())
    g.snapshot["RSI2_REVERSION"] = {"n": 1, "meets_bar": False}
    assert g.risk_multiplier_for("RSI2_REVERSION") == 1.0  # gate blocks entry
    assert g.risk_multiplier_for("MOMENTUM_DEMO") == 1.0  # non-scored
    assert g.risk_multiplier_for(None) == 1.0
    live = ConvictionGate(mode="LIVE", proven={"RSI2_REVERSION"})
    live.snapshot["RSI2_REVERSION"] = {"n": 1, "meets_bar": False}
    assert live.risk_multiplier_for("RSI2_REVERSION") == 1.0


# ── the closed demote band ───────────────────────────────────────────────


@pytest.mark.asyncio
async def test_zombie_band_sharpe_now_demotes():
    # 30 trades alternating +1.0 / -0.9: mean 0.05, pstdev ~0.95 →
    # per-trade Sharpe ~0.053 — inside the OLD [0.05, 0.10) zombie band
    # (kept capital under the 0.05 floor). Under the 0.09 floor it demotes.
    pnls = [1.0 if i % 2 == 0 else -0.9 for i in range(30)]
    g = ConvictionGate(mode="PAPER", proven={"RSI2_REVERSION"})
    ev = ConvictionEvaluator(
        gate=g, db=_FakeDB(), baseline_repo=_FakeBaselineRepo(),
        engine_state_repo=_FakeState(),
    )
    res = await ev._evaluate_one("RSI2_REVERSION", pnls)
    assert res == "OBSERVING"
    assert "RSI2_REVERSION" not in g.proven


@pytest.mark.asyncio
async def test_healthy_sharpe_still_holds_capital():
    # Same construction, clearly-positive edge (mean 0.30, Sharpe ~0.31):
    # stays PROVEN — the tightened floor must not demote a real edge.
    pnls = [1.0 if i % 2 == 0 else -0.4 for i in range(30)]
    g = ConvictionGate(mode="PAPER", proven={"RSI2_REVERSION"})
    ev = ConvictionEvaluator(
        gate=g, db=_FakeDB(), baseline_repo=_FakeBaselineRepo(),
        engine_state_repo=_FakeState(),
    )
    res = await ev._evaluate_one("RSI2_REVERSION", pnls)
    assert res == "PROVEN"


# ── evidence source filter ───────────────────────────────────────────────


@pytest.mark.asyncio
async def test_primary_evidence_filtered_to_paper_live():
    captured: list = []
    ev = ConvictionEvaluator(
        gate=ConvictionGate(mode="PAPER"),
        db=_FakeDB(capture=captured),
        baseline_repo=_FakeBaselineRepo(),
        engine_state_repo=_FakeState(),
    )
    await ev._primary_pnls()
    assert captured, "expected the primary query to execute"
    sql = str(captured[0]).upper()
    assert "SOURCE" in sql and " IN " in sql


@pytest.mark.asyncio
async def test_primary_evidence_excludes_estimated_marks():
    # P.90 C12 — reasons ending "_EST" (no broker fill; pnl booked off a
    # quote mid) are not measurement-grade evidence. The query must carry
    # a NOT LIKE ... ESCAPE filter whose pattern targets the _EST suffix
    # (escaped: LIKE `_` is a single-char wildcard).
    captured: list = []
    ev = ConvictionEvaluator(
        gate=ConvictionGate(mode="PAPER"),
        db=_FakeDB(capture=captured),
        baseline_repo=_FakeBaselineRepo(),
        engine_state_repo=_FakeState(),
    )
    await ev._primary_pnls()
    assert captured
    sql = str(captured[0]).upper()
    assert "NOT LIKE" in sql and "ESCAPE" in sql
    params = captured[0].compile().params.values()
    assert any(isinstance(v, str) and v.endswith("\\_EST") for v in params)


# ── retired-id pruning ───────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_run_once_prunes_retired_ids():
    g = ConvictionGate(
        mode="PAPER", proven={"PAIRS_STAT_ARB", "MOMENTUM_V2"}
    )
    g.snapshot["MOMENTUM_V2"] = {"n": 9}
    g.last_pnls["MOMENTUM_V2"] = [1.0]
    state = _FakeState()
    ev = ConvictionEvaluator(
        gate=g, db=_FakeDB(), baseline_repo=_FakeBaselineRepo(),
        engine_state_repo=state,
    )
    await ev.run_once(["PAIRS_STAT_ARB"], known_ids={"PAIRS_STAT_ARB"})
    assert "MOMENTUM_V2" not in g.proven
    assert "MOMENTUM_V2" not in g.snapshot
    assert "MOMENTUM_V2" not in g.last_pnls
    assert "MOMENTUM_V2" not in state.store["conviction_proven_ids"]


@pytest.mark.asyncio
async def test_run_once_keeps_blocked_ids_in_known_set():
    # A capability-blocked strategy (needs a key) is in known_ids but not in
    # the scored slots — its proven state must survive.
    g = ConvictionGate(
        mode="PAPER", proven={"PAIRS_STAT_ARB", "EARNINGS_SHORT_VOL"}
    )
    ev = ConvictionEvaluator(
        gate=g, db=_FakeDB(), baseline_repo=_FakeBaselineRepo(),
        engine_state_repo=_FakeState(),
    )
    await ev.run_once(
        ["PAIRS_STAT_ARB"],
        known_ids={"PAIRS_STAT_ARB", "EARNINGS_SHORT_VOL"},
    )
    assert "EARNINGS_SHORT_VOL" in g.proven


@pytest.mark.asyncio
async def test_run_once_without_known_ids_prunes_nothing():
    # Back-compat: callers that don't pass known_ids (test doubles, older
    # call sites) keep the exact prior behavior.
    g = ConvictionGate(mode="PAPER", proven={"PAIRS_STAT_ARB", "MOMENTUM_V2"})
    ev = ConvictionEvaluator(
        gate=g, db=_FakeDB(), baseline_repo=_FakeBaselineRepo(),
        engine_state_repo=_FakeState(),
    )
    await ev.run_once(["PAIRS_STAT_ARB"])
    assert "MOMENTUM_V2" in g.proven
