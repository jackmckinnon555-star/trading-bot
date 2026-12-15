"""P.28.B2 — CounterfactualForkRepo unit tests."""
from __future__ import annotations

import pytest

from app.db.repos.counterfactual_fork_repo import CounterfactualForkRepo


@pytest.mark.asyncio
async def test_open_creates_active_fork(db) -> None:
    repo = CounterfactualForkRepo(db)
    fid = await repo.open(
        parent_review_id=42,
        strategy_id="MOMENTUM_V2",
        proposal_kind="PARAM_ADJUSTMENT",
        proposed_change={"param": "max_spread_bps", "to_value": 7.0},
    )
    assert isinstance(fid, int)
    assert fid > 0
    active = await repo.list_active()
    assert len(active) == 1
    assert active[0].id == fid
    assert active[0].strategy_id == "MOMENTUM_V2"
    assert active[0].ts_collapsed is None


@pytest.mark.asyncio
async def test_collapse_writes_verdict(db) -> None:
    repo = CounterfactualForkRepo(db)
    fid = await repo.open(
        parent_review_id=1,
        strategy_id="CALENDAR_SEASONALITY",
        proposal_kind="PARAM_ADJUSTMENT",
        proposed_change={"param": "min_score", "to_value": 1.2},
    )
    ok = await repo.collapse(
        fid,
        operator_decision="REJECTED",
        canonical_pnl=200.0,
        counterfactual_pnl=280.0,
        n_canonical_trades=5,
        n_counterfactual_trades=5,
    )
    assert ok is True
    row = await repo.get(fid)
    assert row is not None
    assert row.operator_decision == "REJECTED"
    assert row.canonical_pnl == pytest.approx(200.0)
    assert row.counterfactual_pnl == pytest.approx(280.0)
    assert row.delta == pytest.approx(80.0)
    assert row.ts_collapsed is not None


@pytest.mark.asyncio
async def test_list_active_excludes_collapsed(db) -> None:
    repo = CounterfactualForkRepo(db)
    fid_a = await repo.open(
        parent_review_id=1,
        strategy_id="A",
        proposal_kind="PARAM_ADJUSTMENT",
        proposed_change={"x": 1},
    )
    fid_b = await repo.open(
        parent_review_id=2,
        strategy_id="B",
        proposal_kind="PARAM_ADJUSTMENT",
        proposed_change={"x": 2},
    )
    await repo.collapse(
        fid_a,
        operator_decision="APPROVED",
        canonical_pnl=10.0,
        counterfactual_pnl=10.0,
    )
    active = await repo.list_active()
    assert {r.id for r in active} == {fid_b}


@pytest.mark.asyncio
async def test_list_by_review_filter(db) -> None:
    repo = CounterfactualForkRepo(db)
    fid_a = await repo.open(
        parent_review_id=99,
        strategy_id="A",
        proposal_kind="PARAM_ADJUSTMENT",
        proposed_change={},
    )
    await repo.open(
        parent_review_id=100,
        strategy_id="B",
        proposal_kind="PARAM_ADJUSTMENT",
        proposed_change={},
    )
    rows_99 = await repo.list_by_review(99)
    assert {r.id for r in rows_99} == {fid_a}


@pytest.mark.asyncio
async def test_to_dict_shape(db) -> None:
    repo = CounterfactualForkRepo(db)
    fid = await repo.open(
        parent_review_id=1,
        strategy_id="X",
        proposal_kind="PARAM_ADJUSTMENT",
        proposed_change={"k": "v"},
    )
    row = await repo.get(fid)
    d = row.to_dict()
    for key in [
        "id",
        "parent_review_id",
        "strategy_id",
        "proposal_kind",
        "proposed_change",
        "ts_started",
        "ts_collapsed",
        "operator_decision",
        "canonical_pnl",
        "counterfactual_pnl",
        "delta",
        "n_canonical_trades",
        "n_counterfactual_trades",
    ]:
        assert key in d
