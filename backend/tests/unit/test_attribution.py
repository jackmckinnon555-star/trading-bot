"""Unit tests for the P.27.E per-tier P&L attribution."""
from __future__ import annotations
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.modules.learning.attribution import (
    TIER_DEFS,
    AttributionReport,
    attribute_pnl,
    build_attribution_report,
    count_tier_decisions,
    _window_floor,
)


def _trade(pnl: float, *, days_ago: int = 1) -> SimpleNamespace:
    return SimpleNamespace(
        pnl=pnl,
        status="CLOSED",
        entry_time=datetime.now(timezone.utc) - timedelta(days=days_ago),
    )


def _audit(action: str, *, days_ago: int = 1) -> SimpleNamespace:
    return SimpleNamespace(
        action=action,
        ts=datetime.now(timezone.utc) - timedelta(days=days_ago),
    )


# ─────────────────────────── count_tier_decisions ───────────────────


def test_count_tier_decisions_groups_correctly():
    rows = [
        _audit("FACTOR_AUTO_MUTED"),
        _audit("FACTOR_AUTO_UNMUTED"),
        _audit("PARAM_TUNED_TIER2"),
        _audit("BACKTEST_VALIDATED_PROPOSAL"),
        _audit("STRATEGY_AUTO_DISABLED"),
        _audit("DRAWDOWN_THROTTLE_50PCT"),
        _audit("PARAM_ADJUSTMENT_APPLIED"),
        _audit("UNKNOWN_ACTION"),  # ignored
    ]
    counts = count_tier_decisions(rows)
    assert counts["TIER_1"] == 2
    assert counts["TIER_2"] == 2
    assert counts["TIER_3"] == 2
    assert counts["TIER_4"] == 1
    assert counts.get("TIER_0_BASELINE", 0) == 0


def test_count_tier_decisions_handles_dict_rows():
    rows = [{"action": "FACTOR_AUTO_MUTED"}, {"action": "PARAM_TUNED_TIER2"}]
    counts = count_tier_decisions(rows)
    assert counts["TIER_1"] == 1
    assert counts["TIER_2"] == 1


# ─────────────────────────── attribute_pnl ──────────────────────────


def test_attribute_pnl_full_decomposition():
    """Verify proportional split semantics on a known fixture."""
    trades = [_trade(p) for p in [10.0, 20.0, -5.0, 15.0]]  # total = 40
    audit = [
        _audit("FACTOR_AUTO_MUTED"),         # T1
        _audit("PARAM_TUNED_TIER2"),         # T2
        _audit("PARAM_TUNED_TIER2"),         # T2
    ]
    tiers, total, n = attribute_pnl(trades, audit_rows=audit)
    assert total == 40.0
    assert n == 4
    by_name = {t.name: t for t in tiers}
    # Baseline 40% of $40 = $16
    assert by_name["TIER_0_BASELINE"].pnl == 16.0
    # Learning pool = 30% of $40 = $12, split 1/3 + 2/3 between T1 and T2.
    assert abs(by_name["TIER_1"].pnl - 4.0) < 1e-2  # 12 * 1/3
    assert abs(by_name["TIER_2"].pnl - 8.0) < 1e-2  # 12 * 2/3
    # T3 + T4 had no decisions → 0.
    assert by_name["TIER_3"].pnl == 0.0
    assert by_name["TIER_4"].pnl == 0.0
    # Regime is the residual.
    assert (
        abs(
            sum(t.pnl for t in tiers) - total
        )
        < 1e-2
    )


def test_attribute_pnl_no_decisions_zeros_learning_tiers():
    """When the bot didn't make a single tier-1..4 decision, all
    learning tiers attribute zero — pool goes to baseline+regime."""
    trades = [_trade(10.0), _trade(20.0)]
    tiers, total, _ = attribute_pnl(trades, audit_rows=[])
    by_name = {t.name: t for t in tiers}
    assert by_name["TIER_1"].pnl == 0.0
    assert by_name["TIER_2"].pnl == 0.0
    assert by_name["TIER_3"].pnl == 0.0
    assert by_name["TIER_4"].pnl == 0.0
    # Baseline + regime account for the full $30.
    assert abs(by_name["TIER_0_BASELINE"].pnl + by_name["REGIME"].pnl - total) < 1e-2


def test_attribute_pnl_zero_total_returns_zeros():
    trades = [_trade(0.0), _trade(0.0)]
    tiers, total, _ = attribute_pnl(trades, audit_rows=[])
    assert total == 0.0
    for t in tiers:
        assert t.pnl == 0.0
        assert t.share_pct == 0.0


def test_attribute_pnl_decision_counts_in_output():
    """Per-tier `n_decisions` field surfaces for the operator."""
    trades = [_trade(10.0)]
    audit = [
        _audit("FACTOR_AUTO_MUTED"),
        _audit("FACTOR_AUTO_MUTED"),
        _audit("PARAM_TUNED_TIER2"),
    ]
    tiers, _, _ = attribute_pnl(trades, audit_rows=audit)
    by_name = {t.name: t for t in tiers}
    assert by_name["TIER_1"].n_decisions == 2
    assert by_name["TIER_2"].n_decisions == 1


# ─────────────────────────── window helper ──────────────────────────


def test_window_floor_today():
    now = datetime(2026, 4, 30, 14, 30, tzinfo=timezone.utc)
    floor = _window_floor("today", now=now)
    assert floor.hour == 0 and floor.minute == 0


def test_window_floor_1m():
    now = datetime(2026, 4, 30, tzinfo=timezone.utc)
    floor = _window_floor("1m", now=now)
    assert (now - floor).days == 30


def test_window_floor_all():
    floor = _window_floor("all")
    assert floor.year < 2010


# ─────────────────────────── build_attribution_report ───────────────


class _FakeTradesRepo:
    def __init__(self, trades):
        self._trades = list(trades)

    async def list_recent(self, *, limit: int = 100):
        return list(self._trades)


class _FakeAuditRepo:
    def __init__(self, rows):
        self._rows = list(rows)

    async def filter(self, *, actions=None, action_prefix=None, limit=100):
        if actions is None:
            return list(self._rows)
        return [r for r in self._rows if getattr(r, "action", None) in actions]


@pytest.mark.asyncio
async def test_build_attribution_report_full_round_trip():
    trades = [_trade(p, days_ago=1) for p in [10.0, 20.0, -5.0]]
    audit = [
        _audit("FACTOR_AUTO_MUTED", days_ago=2),
        _audit("PARAM_TUNED_TIER2", days_ago=3),
        _audit("PARAM_ADJUSTMENT_APPLIED", days_ago=4),
    ]
    rep = await build_attribution_report(
        trades_repo=_FakeTradesRepo(trades),
        audit_repo=_FakeAuditRepo(audit),
        window="30d",
    )
    assert isinstance(rep, AttributionReport)
    assert rep.total_pnl == 25.0
    assert rep.n_trades == 3
    by_name = {t.name: t for t in rep.tiers}
    assert by_name["TIER_1"].n_decisions == 1
    assert by_name["TIER_2"].n_decisions == 1
    assert by_name["TIER_4"].n_decisions == 1
    # Total of all tiers ≈ total_pnl (baseline + learning + regime).
    assert abs(sum(t.pnl for t in rep.tiers) - rep.total_pnl) < 1e-2


@pytest.mark.asyncio
async def test_build_attribution_report_filters_by_window():
    """Trades + audit rows older than the window are excluded."""
    trades = [
        _trade(10.0, days_ago=1),     # in window
        _trade(100.0, days_ago=400),  # out of window
    ]
    audit = [
        _audit("FACTOR_AUTO_MUTED", days_ago=2),     # in
        _audit("FACTOR_AUTO_MUTED", days_ago=400),   # out
    ]
    rep = await build_attribution_report(
        trades_repo=_FakeTradesRepo(trades),
        audit_repo=_FakeAuditRepo(audit),
        window="30d",
    )
    assert rep.total_pnl == 10.0
    assert rep.n_trades == 1
    by_name = {t.name: t for t in rep.tiers}
    assert by_name["TIER_1"].n_decisions == 1


@pytest.mark.asyncio
async def test_build_attribution_report_no_repos_safe():
    rep = await build_attribution_report(
        trades_repo=None, audit_repo=None, window="30d"
    )
    assert rep.total_pnl == 0.0
    assert rep.n_trades == 0


def test_attribution_report_to_dict_shape():
    """The dict shape matches what the API returns."""
    trades = [_trade(10.0)]
    rep_tiers, total, n = attribute_pnl(trades, audit_rows=[])
    rep = AttributionReport(
        window="30d",
        total_pnl=total,
        n_trades=n,
        method="decision_count_v1",
        tiers=rep_tiers,
    )
    d = rep.to_dict()
    assert d["window"] == "30d"
    assert d["method"] == "decision_count_v1"
    assert isinstance(d["tiers"], list)
    assert len(d["tiers"]) == len(TIER_DEFS) + 1  # +1 for REGIME
    for t in d["tiers"]:
        assert "name" in t and "label" in t
        assert "pnl" in t and "share_pct" in t and "n_decisions" in t
