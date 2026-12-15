"""P.101 B2 — strategy correlation is measured on dated, shared trading days.

`pair_correlation_matrix` paired two strategies' per-trade P&L by POSITION,
across every mode; the lifecycle manager halved sleeves on that number.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.modules.analytics.stats import (
    _pearson,
    aligned_pair_correlations,
    daily_pnl_by_et_exit_date,
)
from app.modules.strategies.lifecycle_manager import LifecycleManager

D0 = datetime(2026, 6, 1, 18, 0)  # 14:00 ET


def _t(sid, pnl, day, *, reason="TARGET", source="PAPER", status="CLOSED"):
    return SimpleNamespace(status=status, pnl=pnl, reason=reason, source=source,
                           signal_tags=[f"strat:{sid}"], exit_time=D0 + timedelta(days=day))


class _ES:
    def __init__(self, **d):
        self.store = dict(d)

    async def get(self, k):
        return self.store.get(k)

    async def set(self, k, v):
        self.store[k] = v


class _Audit:
    def __init__(self):
        self.calls = []

    async def record(self, *, action, user="", payload=None):
        self.calls.append((action, payload or {}))


class _Repo:
    def __init__(self, rows):
        self.rows = rows
        self.own_calls = []

    async def own_closed_trades_since(self, *, source, since=None):
        self.own_calls.append(source)
        return [r for r in self.rows if r.source == source]

    async def list_recent(self, limit=2000):
        return self.rows


def _mgr(rows, *, es=None, audit=None, calls=None, mode="PAPER"):
    async def setter(sid, sl):
        if calls is not None:
            calls.append((sid, sl))

    orch = SimpleNamespace(executor=SimpleNamespace(mode=mode), slots={})
    return LifecycleManager(orchestrator=orch, trades_repo=_Repo(rows),
                            engine_state_repo=es or _ES(), audit_logger=audit,
                            sleeve_setter=setter)


def test_positional_pairing_would_see_correlation_that_dates_do_not():
    # A trades days 0-11, B trades days 20-31: identical P&L sequences, no
    # shared day. Position pairing gives rho = 1; dates give nothing.
    pattern = [1.0, -0.5] * 6
    rows = [_t("A", p, i) for i, p in enumerate(pattern)] + [
        _t("B", p, 20 + i) for i, p in enumerate(pattern)
    ]
    assert _pearson(pattern, pattern) == pytest.approx(1.0)
    series = daily_pnl_by_et_exit_date(rows)
    assert aligned_pair_correlations(series, min_days=10) == {"A": {}, "B": {}}


def test_estimated_orphan_and_open_rows_are_excluded():
    rows = [
        _t("A", 5.0, 0), _t("A", 7.0, 1, reason="CLOSE_EST"),
        _t("A", 9.0, 2, reason="ORPHAN_RECOVERED"), _t("A", 3.0, 3, status="OPEN"),
    ]
    assert daily_pnl_by_et_exit_date(rows) == {"A": {(D0).date(): 5.0}}


def test_parity_with_the_report_correlation_on_shared_days():
    from app.modules.reports._p94_sections import _overlap
    from app.modules.reports._p94_sections import _pearson as report_pearson

    rows = []
    for i in range(14):
        rows.append(_t("A", (i % 3) - 1.0 + i * 0.1, i))
        rows.append(_t("B", (i % 4) - 1.5 + i * 0.05, i))
    series = daily_pnl_by_et_exit_date(rows)
    cell = aligned_pair_correlations(series, min_days=10)["A"]["B"]
    xs, ys, k = _overlap(series["A"], series["B"])
    assert cell["n_days"] == k == 14
    assert cell["rho"] == pytest.approx(report_pearson(xs, ys))


@pytest.mark.asyncio
async def test_no_shared_days_means_no_cut():
    pattern = [1.0, -0.5] * 6
    rows = [_t("A", p, i) for i, p in enumerate(pattern)] + [
        _t("B", p, 20 + i) for i, p in enumerate(pattern)
    ]
    calls = []
    cuts = await _mgr(rows, calls=calls)._correlation_aware_cuts(
        sleeves={"A": 0.2, "B": 0.2}, decay_inputs=[])
    assert cuts == [] and calls == []


@pytest.mark.asyncio
async def test_twelve_shared_days_moving_together_cuts():
    pattern = [1.0, -0.5, 2.0, -1.0] * 3
    rows = [_t("A", p, i) for i, p in enumerate(pattern)] + [
        _t("B", p * 1.1, i) for i, p in enumerate(pattern)
    ]
    calls = []
    audit = _Audit()
    cuts = await _mgr(rows, calls=calls, audit=audit)._correlation_aware_cuts(
        sleeves={"A": 0.2, "B": 0.2}, decay_inputs=[])
    assert len(cuts) == 1
    ev = [p for a, p in audit.calls if a == "LIFECYCLE_CORRELATION_EVALUATED"]
    assert ev and ev[0]["pairs"][0]["n_days"] == 12
    assert ev[0]["mode"] == "PAPER"


@pytest.mark.asyncio
async def test_other_mode_rows_are_not_read():
    pattern = [1.0, -0.5, 2.0, -1.0] * 3
    rows = [_t("A", p, i, source="LIVE") for i, p in enumerate(pattern)] + [
        _t("B", p, i, source="LIVE") for i, p in enumerate(pattern)
    ]
    calls = []
    mgr = _mgr(rows, calls=calls, mode="PAPER")
    cuts = await mgr._correlation_aware_cuts(sleeves={"A": 0.2, "B": 0.2}, decay_inputs=[])
    assert cuts == [] and calls == []
    assert mgr.trades_repo.own_calls == ["PAPER"]


@pytest.mark.asyncio
async def test_a_prior_cut_is_kept_when_overlap_is_too_short():
    rows = [_t("A", 1.0, i) for i in range(12)] + [_t("B", 1.0, 30 + i) for i in range(12)]
    es = _ES(correlation_cuts_applied=["A"])
    audit = _Audit()
    await _mgr(rows, es=es, audit=audit)._correlation_aware_cuts(
        sleeves={"A": 0.1, "B": 0.2}, decay_inputs=[])
    assert es.store["correlation_cuts_applied"] == ["A"]
    assert "SLEEVE_RESTORED" not in [a for a, _ in audit.calls]
    assert "LIFECYCLE_CORRELATION_CUT_KEPT" in [a for a, _ in audit.calls]


@pytest.mark.asyncio
async def test_a_prior_cut_clears_with_enough_overlap_and_low_rho():
    rows = []
    for i in range(12):
        s = 1.0 if i % 2 else -1.0
        rows.append(_t("A", 10 * s, i))
        rows.append(_t("B", -10 * s, i))
    es = _ES(correlation_cuts_applied=["A"])
    audit = _Audit()
    await _mgr(rows, es=es, audit=audit)._correlation_aware_cuts(
        sleeves={"A": 0.1, "B": 0.2}, decay_inputs=[])
    assert "A" not in (es.store.get("correlation_cuts_applied") or [])
    assert "SLEEVE_RESTORED" in [a for a, _ in audit.calls]
