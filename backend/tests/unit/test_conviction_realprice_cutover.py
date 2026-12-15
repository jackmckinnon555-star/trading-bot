"""P.73 — the conviction gate's real-price cutover: BASELINE trades before
the cutover (the synthetic random-walk era) are excluded from the record, so
strategies re-prove only on real-price data.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.modules.strategies.conviction_gate import (
    ConvictionEvaluator,
    ConvictionGate,
)

# A record that would clearly graduate (n=32, +ve Sharpe, t>0.5) IF counted.
STRONG = [67.5, -47.5] * 16


class _FakeBaselineRepo:
    """Rows carry an exit_time so the cutover filter can exclude old ones."""

    def __init__(self, rows_by_sid):
        self.rows_by_sid = rows_by_sid

    async def list_for_strategy(self, sid, *, tenant_id="default", limit=2000):
        return list(self.rows_by_sid.get(sid, []))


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


def _rows(pnls, *, exit_dt):
    return [
        SimpleNamespace(status="CLOSED", pnl=p, exit_time=exit_dt)
        for p in pnls
    ]


@pytest.mark.asyncio
async def test_pre_cutover_synthetic_rows_are_excluded():
    old = datetime(2026, 6, 1)          # synthetic era
    cutover = datetime(2026, 7, 7)       # real-price cutover
    gate = ConvictionGate(mode="PAPER", proven=set())
    ev = ConvictionEvaluator(
        gate=gate,
        db=_FakeDB(),
        baseline_repo=_FakeBaselineRepo({"X": _rows(STRONG, exit_dt=old)}),
        baseline_since=cutover,
    )
    res = await ev.run_once(["X"])
    # All evidence predates the cutover → no sample → stays OBSERVING.
    assert res["X"] == "OBSERVING"
    assert "X" not in gate.proven


@pytest.mark.asyncio
async def test_post_cutover_rows_count_normally():
    cutover = datetime(2026, 7, 7)
    fresh = cutover + timedelta(days=1)
    gate = ConvictionGate(mode="PAPER", proven=set())
    ev = ConvictionEvaluator(
        gate=gate,
        db=_FakeDB(),
        baseline_repo=_FakeBaselineRepo({"X": _rows(STRONG, exit_dt=fresh)}),
        baseline_since=cutover,
    )
    res = await ev.run_once(["X"])
    # Real-price record that clears the bar → graduates.
    assert res["X"] == "PROVEN"
    assert "X" in gate.proven


@pytest.mark.asyncio
async def test_no_cutover_counts_all_rows_legacy():
    # baseline_since=None → legacy behavior (every row counts).
    old = datetime(2026, 6, 1)
    gate = ConvictionGate(mode="PAPER", proven=set())
    ev = ConvictionEvaluator(
        gate=gate,
        db=_FakeDB(),
        baseline_repo=_FakeBaselineRepo({"X": _rows(STRONG, exit_dt=old)}),
        baseline_since=None,
    )
    res = await ev.run_once(["X"])
    assert res["X"] == "PROVEN"


def test_empty_seed_stands_everything_down():
    # The lifespan builds the post-cutover gate with proven=set(); hydrate
    # keeps the (empty) seed on an empty stored value → nothing proven.
    gate = ConvictionGate(mode="PAPER", proven=set())
    gate.hydrate([])
    assert gate.proven == set()
    assert gate.is_proven("PAIRS_STAT_ARB") is False
