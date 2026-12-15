"""P.77.B1 — cadence-aware graduation (the low-cadence bar).

The standard n>=25-in-180-days bar is structurally UNREACHABLE for the daily
roster (IBS ~18 trades/180d, RSI2 ~11, 52WK ~8, CROSS_ASSET ~2-3) — the gate
could demote them but never graduate them. The alternative low-cadence bar
trades sample size for STRICTLY HIGHER per-trade evidence, pre-registered in
the approved P.77 plan BEFORE any record was inspected:

    n >= 12  AND  record_span_days >= 90  AND  exp > 0
    AND  sharpe >= 0.15 (vs 0.10)  AND  t-stat >= 1.0 (vs 0.5)

Demotion is SYMMETRIC: a span-qualified record is judged on the same smaller
sample it can graduate on. An UNKNOWN span (test doubles / repos without span
collection) leaves the bar inapplicable — the standard bar governs, exactly
as before P.77.B1.

Fixture shapes (per-trade Sharpe = mean/pstdev; t = Sharpe*sqrt(n)):
  GOOD_12   8x +10 / 4x -5   -> mean 5.0, sd 7.07, Sharpe 0.707, t 2.45  (clears)
  WEAK_12   [11, -9]*6       -> mean 1.0, sd 10,   Sharpe 0.10,  t 0.35  (fails floors)
  BLEED_12  [-11, 9]*6       -> mean -1.0, exp<=0; fast_t -0.32 (> -1, no fast demote)
  STD_30    [11, -9]*15      -> Sharpe 0.10, t 0.55 — clears the STANDARD bar
                                while failing the low-cadence Sharpe floor.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.modules.strategies.conviction_gate import (
    ConvictionEvaluator,
    ConvictionGate,
    _t_stat,
    conviction_stats,
)

GOOD_12 = [10.0, 10.0, -5.0] * 4          # n=12, Sharpe ~0.707, t ~2.45
WEAK_12 = [11.0, -9.0] * 6                # n=12, Sharpe 0.10,  t ~0.35
BLEED_12 = [-11.0, 9.0] * 6               # n=12, mean -1.0 (exp <= 0)
STD_30 = [11.0, -9.0] * 15                # n=30, Sharpe 0.10, t ~0.55

_T0 = datetime(2026, 4, 1, 12, 0, 0)


def _rows(pnls: list[float], span_days: float | None):
    """Fake baseline rows; exit_times evenly spread over `span_days` (or no
    exit_time at all when span_days is None — the span-unknown case)."""
    n = len(pnls)
    out = []
    for i, p in enumerate(pnls):
        et = None
        if span_days is not None:
            step = span_days / (n - 1) if n > 1 else 0.0
            et = _T0 + timedelta(days=i * step)
        out.append(SimpleNamespace(status="CLOSED", pnl=p, exit_time=et))
    return out


class _FakeBaselineRepo:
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


def _ev(gate, rows_by_sid):
    return ConvictionEvaluator(
        gate=gate, db=_FakeDB(), baseline_repo=_FakeBaselineRepo(rows_by_sid)
    )


def test_fixture_shapes_match_the_documented_stats():
    n, exp, sh = conviction_stats(GOOD_12)
    assert (n, exp) == (12, pytest.approx(5.0))
    assert sh == pytest.approx(0.707, abs=0.005)
    assert _t_stat(n, sh) == pytest.approx(2.45, abs=0.03)
    _, exp_w, sh_w = conviction_stats(WEAK_12)
    assert exp_w == pytest.approx(1.0) and sh_w == pytest.approx(0.10, abs=0.001)
    _, exp_b, _sh_b = conviction_stats(BLEED_12)
    assert exp_b == pytest.approx(-1.0)
    n_s, exp_s, sh_s = conviction_stats(STD_30)
    assert n_s == 30 and exp_s == pytest.approx(1.0)
    assert sh_s == pytest.approx(0.10, abs=0.001)
    assert _t_stat(n_s, sh_s) == pytest.approx(0.548, abs=0.01)


@pytest.mark.asyncio
async def test_low_cadence_graduates_high_evidence_over_90_days():
    """n=12 over a 95-day span with Sharpe 0.707 / t 2.45 graduates via the
    low-cadence bar (was structurally impossible before P.77.B1)."""
    g = ConvictionGate(mode="PAPER")
    ev = _ev(g, {"IBS_REVERSION": _rows(GOOD_12, span_days=95.0)})
    out = await ev._evaluate_one("IBS_REVERSION", [])
    assert out == "PROVEN"
    snap = g.snapshot["IBS_REVERSION"]
    assert snap["bar"] == "low_cadence"
    assert snap["span_days"] == pytest.approx(95.0, abs=0.5)


@pytest.mark.asyncio
async def test_low_cadence_rejects_a_short_span():
    """The same strong record over only 60 days does NOT graduate — a lucky
    fortnight (or month) can't clear the bar; the span floor is the point."""
    g = ConvictionGate(mode="PAPER")
    ev = _ev(g, {"IBS_REVERSION": _rows(GOOD_12, span_days=60.0)})
    assert await ev._evaluate_one("IBS_REVERSION", []) == "OBSERVING"
    assert "IBS_REVERSION" not in g.proven


@pytest.mark.asyncio
async def test_low_cadence_rejects_weak_per_trade_evidence():
    """Span-qualified but Sharpe 0.10 / t 0.35 fails the STRICTLY-HIGHER
    floors (0.15 / 1.0) — a small sample needs stronger evidence, not equal."""
    g = ConvictionGate(mode="PAPER")
    ev = _ev(g, {"RSI2_REVERSION": _rows(WEAK_12, span_days=95.0)})
    assert await ev._evaluate_one("RSI2_REVERSION", []) == "OBSERVING"


@pytest.mark.asyncio
async def test_low_cadence_rejects_below_min_n():
    """A long span alone is not enough — fewer than 12 trades never graduates
    on the low-cadence bar regardless of Sharpe."""
    g = ConvictionGate(mode="PAPER")
    ev = _ev(g, {"CROSS_ASSET_DUAL_MOM": _rows(GOOD_12[:9], span_days=150.0)})
    assert await ev._evaluate_one("CROSS_ASSET_DUAL_MOM", []) == "OBSERVING"


@pytest.mark.asyncio
async def test_symmetric_demote_at_low_cadence_sample():
    """SYMMETRY: a span-qualified PROVEN strategy with a 12-trade negative
    record demotes at n=12 (before P.77.B1 it needed n>=25 to demote, so a
    low-cadence graduate could never be stood down on its own sample size)."""
    g = ConvictionGate(mode="PAPER")
    g.proven.add("IBS_REVERSION")
    ev = _ev(g, {"IBS_REVERSION": _rows(BLEED_12, span_days=95.0)})
    out = await ev._evaluate_one("IBS_REVERSION", [])
    assert out == "OBSERVING"
    assert "IBS_REVERSION" not in g.proven


@pytest.mark.asyncio
async def test_small_sample_demote_requires_span_qualification():
    """The smaller demote sample is gated on the SAME span qualification — a
    12-trade negative record over only 60 days does NOT demote (n < 25, no
    fast-demote significance), same as before P.77.B1."""
    g = ConvictionGate(mode="PAPER")
    g.proven.add("IBS_REVERSION")
    ev = _ev(g, {"IBS_REVERSION": _rows(BLEED_12, span_days=60.0)})
    assert await ev._evaluate_one("IBS_REVERSION", []) == "PROVEN"
    assert "IBS_REVERSION" in g.proven


@pytest.mark.asyncio
async def test_standard_bar_unchanged_and_labeled():
    """A record clearing the STANDARD bar (n=30, Sharpe 0.10, t 0.55) still
    graduates even though it fails the low-cadence Sharpe floor — the new bar
    is an OR-branch, never a tightening of the standard path."""
    g = ConvictionGate(mode="PAPER")
    ev = _ev(g, {"MOMENTUM_V2": _rows(STD_30, span_days=95.0)})
    out = await ev._evaluate_one("MOMENTUM_V2", [])
    assert out == "PROVEN"
    assert g.snapshot["MOMENTUM_V2"]["bar"] == "standard"


@pytest.mark.asyncio
async def test_unknown_span_keeps_low_cadence_inapplicable():
    """Rows without exit_time (test doubles / repos that predate span
    collection) leave the span unknown → the low-cadence bar does not apply
    and the strong 12-trade record stays OBSERVING (conservative default)."""
    g = ConvictionGate(mode="PAPER")
    ev = _ev(g, {"IBS_REVERSION": _rows(GOOD_12, span_days=None)})
    assert await ev._evaluate_one("IBS_REVERSION", []) == "OBSERVING"
    assert g.snapshot["IBS_REVERSION"]["span_days"] is None
    assert g.snapshot["IBS_REVERSION"]["bar"] == "standard"


@pytest.mark.asyncio
async def test_low_cadence_floors_are_the_evaluator_fields():
    """Raising the low-cadence Sharpe floor above the record's 0.707 blocks
    the graduation — proves the bar is the pre-registered floors, not an
    unrelated gate."""
    g = ConvictionGate(mode="PAPER")
    ev = _ev(g, {"IBS_REVERSION": _rows(GOOD_12, span_days=95.0)})
    ev.low_cadence_sharpe_min = 0.9
    assert await ev._evaluate_one("IBS_REVERSION", []) == "OBSERVING"


@pytest.mark.asyncio
async def test_graduation_audit_names_the_bar():
    """The CONVICTION_GRADUATED audit row records WHICH bar graduated (the
    honesty surface: a low-cadence graduation is visibly a low-cadence one)."""

    class _Audit:
        def __init__(self):
            self.rows = []

        async def record(self, *, action, user, payload):
            self.rows.append((action, payload))

    g = ConvictionGate(mode="PAPER")
    audit = _Audit()
    ev = _ev(g, {"IBS_REVERSION": _rows(GOOD_12, span_days=95.0)})
    ev.audit_logger = audit
    await ev._evaluate_one("IBS_REVERSION", [])
    assert audit.rows, "graduation must emit an audit row"
    action, payload = audit.rows[0]
    assert action == "CONVICTION_GRADUATED"
    assert payload["bar"] == "low_cadence"


@pytest.mark.asyncio
async def test_primary_source_uses_primary_spans():
    """Once a strategy is judged on PRIMARY fills alone (>= PRIMARY_TRUST_N),
    the span comes from the primary record: 24 real fills over 95 days with a
    strong edge graduate via the low-cadence bar (n=24 < min_trades=25)."""
    g = ConvictionGate(mode="PAPER")
    ev = _ev(g, {})  # no baseline rows at all
    ev._primary_spans["RSI2_REVERSION"] = (_T0, _T0 + timedelta(days=95))
    out = await ev._evaluate_one("RSI2_REVERSION", GOOD_12 * 2)  # 24 fills
    assert out == "PROVEN"
    snap = g.snapshot["RSI2_REVERSION"]
    assert snap["source"] == "primary"
    assert snap["bar"] == "low_cadence"


class _GroupedSpanRepo:
    """A grouped repo double that fills collect_spans — the run_once plumbing."""

    def __init__(self, pnls_by_sid, spans_by_sid):
        self.pnls_by_sid = pnls_by_sid
        self.spans_by_sid = spans_by_sid

    async def closed_pnls_by_strategy(
        self, *, tenant_id="default", since=None, collect_spans=None
    ):
        if collect_spans is not None:
            collect_spans.update(self.spans_by_sid)
        return {k: list(v) for k, v in self.pnls_by_sid.items()}

    async def list_for_strategy(self, sid, *, tenant_id="default", limit=2000):
        raise AssertionError("grouped path must be used")


class _LegacyGroupedRepo:
    """A grouped repo double WITHOUT the collect_spans kwarg (pre-P.77.B1
    signature) — run_once must fall back to the plain call."""

    def __init__(self, pnls_by_sid):
        self.pnls_by_sid = pnls_by_sid

    async def closed_pnls_by_strategy(self, *, tenant_id="default", since=None):
        return {k: list(v) for k, v in self.pnls_by_sid.items()}

    async def list_for_strategy(self, sid, *, tenant_id="default", limit=2000):
        raise AssertionError("grouped path must be used")


@pytest.mark.asyncio
async def test_run_once_grouped_spans_graduate_low_cadence():
    g = ConvictionGate(mode="PAPER")
    repo = _GroupedSpanRepo(
        {"IBS_REVERSION": list(GOOD_12)},
        {"IBS_REVERSION": (_T0, _T0 + timedelta(days=95))},
    )
    ev = ConvictionEvaluator(gate=g, db=_FakeDB(), baseline_repo=repo)
    res = await ev.run_once(["IBS_REVERSION"])
    assert res["IBS_REVERSION"] == "PROVEN"
    assert g.snapshot["IBS_REVERSION"]["bar"] == "low_cadence"


@pytest.mark.asyncio
async def test_run_once_legacy_grouped_repo_still_works():
    """A repo that predates collect_spans keeps working (TypeError fallback);
    spans stay unknown so the low-cadence bar simply doesn't apply."""
    g = ConvictionGate(mode="PAPER")
    repo = _LegacyGroupedRepo({"IBS_REVERSION": list(GOOD_12)})
    ev = ConvictionEvaluator(gate=g, db=_FakeDB(), baseline_repo=repo)
    res = await ev.run_once(["IBS_REVERSION"])
    assert res["IBS_REVERSION"] == "OBSERVING"  # strong record, unknown span
    assert g.snapshot["IBS_REVERSION"]["span_days"] is None


# ── P.78.A1 — the snapshot carries the evaluator's OWN bar verdicts (raw
# values + authoritative booleans) so no consumer ever recomputes them from
# display-rounded stats. ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_snapshot_carries_raw_span_and_authoritative_verdicts():
    """Snapshot stores the RAW span (not a display rounding) plus the
    evaluator's own span_qualified / meets_bar booleans."""
    g = ConvictionGate(mode="PAPER")
    ev = _ev(g, {"IBS_REVERSION": _rows(GOOD_12, span_days=95.0)})
    assert await ev._evaluate_one("IBS_REVERSION", []) == "PROVEN"
    snap = g.snapshot["IBS_REVERSION"]
    assert snap["span_qualified"] is True
    assert snap["meets_bar"] is True
    assert snap["span_days"] == pytest.approx(95.0, abs=0.01)


@pytest.mark.asyncio
async def test_rounding_boundary_span_never_qualifies():
    """THE P.78.A1 regression: a raw 89.97-day span must NOT qualify for the
    90-day low-cadence floor. Before the fix, the snapshot stored
    round(89.97, 1) == 90.0 and the API recomputed qualification from that
    rounded value — rendering PROVEN up to one full eval cycle early."""
    g = ConvictionGate(mode="PAPER")
    ev = _ev(g, {"IBS_REVERSION": _rows(GOOD_12, span_days=89.97)})
    assert await ev._evaluate_one("IBS_REVERSION", []) == "OBSERVING"
    snap = g.snapshot["IBS_REVERSION"]
    # Raw storage — 89.97 stays 89.97, and the verdicts say NOT qualified.
    assert snap["span_days"] == pytest.approx(89.97, abs=0.01)
    assert snap["span_days"] < 90.0
    assert snap["span_qualified"] is False
    assert snap["meets_bar"] is False
    assert "IBS_REVERSION" not in g.proven


@pytest.mark.asyncio
async def test_meets_bar_computed_for_already_proven_strategies_too():
    """The bar verdict is computed UNCONDITIONALLY (not only in the
    graduation branch): a seeded/held strategy whose record does NOT clear
    the bar snapshots meets_bar=False (the API renders it UNLOCKED, never
    PROVEN), while one that does clears snapshots meets_bar=True."""
    g = ConvictionGate(mode="PAPER")
    g.proven.add("IBS_REVERSION")
    # WEAK_12: Sharpe 0.10 >= demote floor 0.05 (no demote) but fails BOTH
    # graduation bars -> stays PROVEN-held with meets_bar False.
    ev = _ev(g, {"IBS_REVERSION": _rows(WEAK_12, span_days=95.0)})
    assert await ev._evaluate_one("IBS_REVERSION", []) == "PROVEN"
    assert g.snapshot["IBS_REVERSION"]["meets_bar"] is False

    g2 = ConvictionGate(mode="PAPER")
    g2.proven.add("IBS_REVERSION")
    ev2 = _ev(g2, {"IBS_REVERSION": _rows(GOOD_12, span_days=95.0)})
    assert await ev2._evaluate_one("IBS_REVERSION", []) == "PROVEN"
    assert g2.snapshot["IBS_REVERSION"]["meets_bar"] is True


@pytest.mark.asyncio
async def test_snapshot_stores_raw_stats_not_display_rounded():
    """expectancy/sharpe are stored RAW (rounding happens only at the API
    row); a sharpe that would round UP to a floor must not be stored as the
    rounded value."""
    g = ConvictionGate(mode="PAPER")
    ev = _ev(g, {"IBS_REVERSION": _rows(GOOD_12, span_days=95.0)})
    await ev._evaluate_one("IBS_REVERSION", [])
    snap = g.snapshot["IBS_REVERSION"]
    n, exp, sharpe = conviction_stats(GOOD_12)
    assert snap["expectancy"] == exp  # exact, not round(exp, 4)
    assert snap["sharpe"] == sharpe  # exact, not round(sharpe, 3)
