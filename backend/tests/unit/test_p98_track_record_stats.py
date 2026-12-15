"""P.98 B3 — per-strategy turnover + realized cost as first-class stats.

`TrackRecordWriter._compute_snapshot` now fills the (previously unused)
`strategy_track_record.metadata_json` column with
  {"turnover": {...}, "realized_cost": {...}, "pnl_by_regime": {...}}
computed purely from the strategy's CLOSED trades in the window. The math
is pinned here against hand-computed numbers; the honesty rules (None at
n=0, None-tolerant reads of the B2 round-trip column, labelled sources)
are pinned explicitly. Also: `load_backtest_records` skips any results
JSON marked `"superseded": true`.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest

from app.api.strategies import _snapshot_metadata_stats
from app.modules.reports import report_file_writer as rfw
from app.modules.reports.deep_sections import build_turnover_cost_rows
from app.modules.strategies import track_record_writer as trw
from app.modules.strategies.track_record_writer import (
    TURNOVER_NOTE,
    TrackRecordWriter,
    compute_turnover_cost_stats,
    load_backtest_records,
)

NOW = datetime(2026, 9, 9, 12, 0, tzinfo=UTC)


def _trade(**fields: Any) -> SimpleNamespace:
    """A synthetic CLOSED trade. NOTE: deliberately has NO
    `realized_slippage_bps_round_trip` attribute unless the test adds it —
    that column is being added by P.98 B2 and may not exist on the model."""
    base: dict[str, Any] = {
        "symbol": "AAPL",
        "side": "BUY",
        "status": "CLOSED",
        "qty": 10,
        "entry_price": 100.0,
        "exit_price": 102.0,
        "pnl": 20.0,
        "entry_time": NOW - timedelta(days=3),
        "exit_time": NOW - timedelta(days=1),
        "signal_tags": ["strat:STRAT_A"],
        "slippage_bps": 4.0,
        "cost_drag_bps": None,
        "regime_at_entry": "BULL",
    }
    base.update(fields)
    return SimpleNamespace(**base)


# Trade A: 10 @ 100 -> 102, held 2 d, +20, round-trip slippage 6 bps, BULL.
# Trade B: 5 @ 200 -> 190, held 8 d, -50, NO round-trip attr, cost_drag 10 bps,
#          regime_at_entry None -> "UNKNOWN".
def _two_trades() -> list[SimpleNamespace]:
    a = _trade(realized_slippage_bps_round_trip=6.0)
    b = _trade(
        symbol="MSFT",
        qty=5,
        entry_price=200.0,
        exit_price=190.0,
        pnl=-50.0,
        entry_time=NOW - timedelta(days=10),
        exit_time=NOW - timedelta(days=2),
        slippage_bps=4.0,
        cost_drag_bps=10.0,
        regime_at_entry=None,
    )
    return [a, b]


# ─────────────────────── the math, by hand ───────────────────────


def test_turnover_stats_match_hand_computation():
    meta = compute_turnover_cost_stats(_two_trades(), now=NOW, window_days=30)
    assert meta is not None
    t = meta["turnover"]
    assert t["n_closed"] == 2
    assert t["window_days"] == 30
    # 2 x 30.4375 / 30
    assert t["round_trips_per_month"] == pytest.approx(2.03, abs=0.005)
    assert t["avg_hold_days"] == pytest.approx(5.0)  # (2 + 8) / 2
    assert t["n_closed_30d"] == 2
    # A: 1000 + 1020 ; B: 1000 + 950
    assert t["traded_notional_30d"] == pytest.approx(3970.0)
    # time-weighted: (1000 x 2 d + 1000 x 8 d) / 30 d
    assert t["avg_deployed_notional"] == pytest.approx(333.33, abs=0.01)
    # one-sided: (3970 / 2) / 333.33 x 100
    assert t["one_sided_monthly_turnover_pct"] == pytest.approx(595.5, abs=0.05)
    assert t["note"] == TURNOVER_NOTE
    assert "100% per hold-month" in t["note"]


def test_realized_cost_prefers_round_trip_and_labels_the_source():
    meta = compute_turnover_cost_stats(_two_trades(), now=NOW, window_days=30)
    c = meta["realized_cost"]
    # p50 of the ONE trade that carried the round-trip column.
    assert c["realized_slippage_bps_round_trip_p50"] == pytest.approx(6.0)
    assert c["slippage_source"] == "round_trip"
    # A: 6 bps x $1000 / 1e4 = 0.60 ; B (fallback): 10 bps x $1000 / 1e4 = 1.00
    assert c["realized_cost_dollars"] == pytest.approx(1.60)
    assert c["gross_positive_pnl"] == pytest.approx(20.0)
    assert c["realized_cost_pct_of_gross"] == pytest.approx(8.0)  # 1.6 / 20
    assert c["cost_source"] == "mixed"
    assert c["cost_source_counts"] == {
        "round_trip_bps": 1, "cost_drag_bps": 1, "none": 0,
    }


def test_pnl_by_regime_buckets_with_unknown_for_missing_regime():
    meta = compute_turnover_cost_stats(_two_trades(), now=NOW, window_days=30)
    assert meta["pnl_by_regime"] == {
        "BULL": {"n": 1, "pnl": 20.0},
        "UNKNOWN": {"n": 1, "pnl": -50.0},
    }


def test_slippage_falls_back_to_one_way_when_round_trip_column_absent():
    trades = [
        _trade(slippage_bps=2.0, pnl=10.0),
        _trade(slippage_bps=-4.0, pnl=10.0),  # abs() applied
        _trade(slippage_bps=8.0, pnl=10.0),
    ]
    meta = compute_turnover_cost_stats(trades, now=NOW, window_days=30)
    c = meta["realized_cost"]
    assert c["realized_slippage_bps_round_trip_p50"] == pytest.approx(4.0)
    assert c["slippage_source"] == "one_way_slippage_bps"
    # No trade carried a cost source → cost is UNKNOWN, not zero.
    assert c["cost_source"] == "none"
    assert c["realized_cost_dollars"] is None
    assert c["realized_cost_pct_of_gross"] is None
    assert c["cost_source_counts"] == {
        "round_trip_bps": 0, "cost_drag_bps": 0, "none": 3,
    }


def test_no_slippage_columns_at_all_yields_none_not_zero():
    trades = [_trade(slippage_bps=None), _trade(slippage_bps=None)]
    meta = compute_turnover_cost_stats(trades, now=NOW, window_days=30)
    c = meta["realized_cost"]
    assert c["realized_slippage_bps_round_trip_p50"] is None
    assert c["slippage_source"] is None


def test_cost_pct_is_none_when_no_gross_wins():
    trades = [_trade(pnl=-5.0, cost_drag_bps=10.0)]
    meta = compute_turnover_cost_stats(trades, now=NOW, window_days=30)
    c = meta["realized_cost"]
    assert c["cost_source"] == "cost_drag_bps"
    assert c["realized_cost_dollars"] == pytest.approx(1.0)
    assert c["gross_positive_pnl"] == 0.0
    assert c["realized_cost_pct_of_gross"] is None  # 0 in the denominator


def test_single_name_full_month_hold_is_100pct_by_construction():
    """The note's claim, pinned: one entry + one exit spanning the whole
    trailing 30 d → one-sided turnover = 100%."""
    trades = [
        _trade(
            entry_time=NOW - timedelta(days=30),
            exit_time=NOW,
            entry_price=100.0,
            exit_price=100.0,
        )
    ]
    meta = compute_turnover_cost_stats(trades, now=NOW, window_days=30)
    assert meta["turnover"]["one_sided_monthly_turnover_pct"] == pytest.approx(100.0)


def test_trades_closed_outside_trailing_30d_do_not_count_toward_notional():
    old = _trade(
        entry_time=NOW - timedelta(days=45), exit_time=NOW - timedelta(days=40)
    )
    meta = compute_turnover_cost_stats([old], now=NOW, window_days=60)
    t = meta["turnover"]
    assert t["n_closed"] == 1
    assert t["n_closed_30d"] == 0
    assert t["traded_notional_30d"] is None
    assert t["avg_deployed_notional"] is None
    assert t["one_sided_monthly_turnover_pct"] is None
    assert t["avg_hold_days"] == pytest.approx(5.0)  # hold still measured


def test_naive_datetimes_are_treated_as_utc():
    naive_now = NOW.replace(tzinfo=None)
    trades = [
        _trade(
            entry_time=naive_now - timedelta(days=3),
            exit_time=naive_now - timedelta(days=1),
        )
    ]
    meta = compute_turnover_cost_stats(trades, now=naive_now, window_days=30)
    assert meta["turnover"]["avg_hold_days"] == pytest.approx(2.0)


# ─────────────────────── n = 0 → None, never invented ───────────────────────


def test_n_zero_yields_none():
    assert compute_turnover_cost_stats([], now=NOW, window_days=30) is None
    w = TrackRecordWriter(db=None)
    snap = w._compute_snapshot(
        tenant_id="default",
        strategy_id="STRAT_A",
        trades=[],
        snapshot_at=NOW,
        backtest_sharpe=None,
    )
    assert snap.n_trades == 0
    assert snap.metadata_json is None
    assert snap.to_repo_kwargs()["metadata_json"] is None


def test_compute_snapshot_fills_metadata_and_keeps_legacy_fields():
    w = TrackRecordWriter(db=None)
    snap = w._compute_snapshot(
        tenant_id="default",
        strategy_id="STRAT_A",
        trades=_two_trades(),
        snapshot_at=NOW,
        backtest_sharpe=None,
    )
    assert snap.n_trades == 2
    assert snap.wins == 1
    assert snap.losses == 1
    assert snap.total_pnl == pytest.approx(-30.0)
    # Legacy one-way p50 is unchanged by the new block.
    assert snap.realized_slippage_bps_p50 == pytest.approx(4.0)
    meta = snap.metadata_json
    assert set(meta) == {
        "schema", "computed_at", "turnover", "realized_cost", "pnl_by_regime",
    }
    assert meta["computed_at"] == NOW.isoformat()


# ─────────────────────── round trip through a fake repo ───────────────────────


class _FakeStrategyRepo:
    inserted: ClassVar[list[dict[str, Any]]] = []

    def __init__(self, db) -> None:
        self.db = db

    async def insert_snapshot(self, **fields: Any) -> int:
        type(self).inserted.append(dict(fields))
        return len(type(self).inserted)


@pytest.mark.asyncio
async def test_metadata_round_trips_through_repo_insert(monkeypatch):
    _FakeStrategyRepo.inserted = []
    monkeypatch.setattr(trw, "StrategyRepo", _FakeStrategyRepo)
    w = TrackRecordWriter(db=object(), tenant_id="default", lookback_days=30)

    async def _groups(*, cutoff_dt):
        return {"STRAT_A": _two_trades()}

    monkeypatch.setattr(w, "_load_groups", _groups)

    snaps = await w.run(now=NOW, dry_run=False)

    assert len(snaps) == 1
    assert len(_FakeStrategyRepo.inserted) == 1
    row = _FakeStrategyRepo.inserted[0]
    assert row["strategy_id"] == "STRAT_A"
    meta = row["metadata_json"]
    assert meta["turnover"]["n_closed"] == 2
    assert meta["realized_cost"]["cost_source"] == "mixed"
    assert meta["pnl_by_regime"]["UNKNOWN"]["n"] == 1
    # It is a plain JSON-serialisable dict (the column is JSON).
    json.dumps(meta)


# ─────────────────────── API surface (None-tolerant) ───────────────────────


def test_api_row_reader_is_none_tolerant():
    # Pre-P.98 snapshot / test double without the attribute.
    assert _snapshot_metadata_stats(SimpleNamespace()) == {
        "turnover": None, "realized_cost": None, "pnl_by_regime": None,
    }
    assert _snapshot_metadata_stats(None) == {
        "turnover": None, "realized_cost": None, "pnl_by_regime": None,
    }
    assert _snapshot_metadata_stats(SimpleNamespace(metadata_json=None))[
        "turnover"
    ] is None
    assert _snapshot_metadata_stats(SimpleNamespace(metadata_json="junk"))[
        "realized_cost"
    ] is None


def test_api_row_reader_surfaces_sub_dicts():
    meta = compute_turnover_cost_stats(_two_trades(), now=NOW, window_days=30)
    out = _snapshot_metadata_stats(SimpleNamespace(metadata_json=meta))
    assert out["turnover"] is meta["turnover"]
    assert out["realized_cost"] is meta["realized_cost"]
    assert out["pnl_by_regime"] == {
        "BULL": {"n": 1, "pnl": 20.0},
        "UNKNOWN": {"n": 1, "pnl": -50.0},
    }


# ─────────────────────── deep report line ───────────────────────


def test_deep_turnover_rows_tolerate_absence_and_render_self_contained():
    meta = compute_turnover_cost_stats(_two_trades(), now=NOW, window_days=30)
    latest = {
        "ALPHA": SimpleNamespace(metadata_json=meta),
        "LEGACY": SimpleNamespace(),                 # pre-P.98 double
        "EMPTY": SimpleNamespace(metadata_json=None),
    }
    rows = build_turnover_cost_rows(latest, period_sids=["ALPHA"])
    assert [r["strategy_id"] for r in rows] == ["ALPHA"]
    r = rows[0]
    assert r["one_sided_monthly_turnover_pct"] == pytest.approx(595.5, abs=0.05)
    assert r["realized_cost_pct_of_gross"] == pytest.approx(8.0)
    assert r["cost_source"] == "mixed"
    assert r["traded_this_period"] is True
    assert build_turnover_cost_rows({}) == []
    assert build_turnover_cost_rows(None) == []

    html_out = rfw.render_html(
        cadence="weekly", period_label="2026-W37",
        payload={"total_pnl": -30.0, "trades": 2, "deep": {"turnover_cost": rows}},
        narrative_md=None,
    )
    assert "Designed turnover vs realized cost" in html_out
    assert "ALPHA" in html_out
    assert "100% per hold-month" in html_out
    # Self-containment contract (mirrors test_report_file_writer).
    assert "src=" not in html_out
    assert "<link" not in html_out
    assert "http://" not in html_out


def test_deep_turnover_row_renders_dashes_for_missing_values():
    rows = [{
        "strategy_id": "BETA", "n_closed": None, "round_trips_per_month": None,
        "avg_hold_days": None, "one_sided_monthly_turnover_pct": None,
        "realized_slippage_bps_round_trip_p50": None, "slippage_source": None,
        "realized_cost_pct_of_gross": None, "cost_source": "none", "note": None,
    }]
    html_out = rfw.render_html(
        cadence="daily", period_label="2026-09-09",
        payload={"deep": {"turnover_cost": rows}}, narrative_md=None,
    )
    assert "Designed turnover vs realized cost" in html_out
    assert "BETA" in html_out
    assert "—" in html_out


# ─────────────────────── superseded backtest JSON ───────────────────────


def _write_results(
    d: Path, name: str, *, sharpe: float, finished: str, **extra: Any
) -> None:
    payload = {
        "strategy_id": "STRAT_A",
        "sharpe_net_annualized": sharpe,
        "finished_at": finished,
        "bar_source": "alpaca",
    }
    payload.update(extra)
    (d / name).write_text(json.dumps(payload), encoding="utf-8")


def test_superseded_backtest_json_is_skipped(tmp_path: Path):
    bt = tmp_path / "backtest"
    bt.mkdir()
    # NEWER but explicitly retired — must lose to the older genuine record.
    _write_results(
        bt, "STRAT_A-new-results.json", sharpe=0.90,
        finished="2026-05-01T00:00:00+00:00", superseded=True,
    )
    _write_results(
        bt, "STRAT_A-old-results.json", sharpe=0.30,
        finished="2026-01-01T00:00:00+00:00",
    )
    recs = load_backtest_records(bt)
    assert recs["STRAT_A"].sharpe_net == pytest.approx(0.30)
    assert recs["STRAT_A"].path.endswith("STRAT_A-old-results.json")

    # Through the writer's own lookup too.
    w = TrackRecordWriter(db=None, backtest_results_dir=bt)
    assert w._load_backtest_sharpes() == {"STRAT_A": pytest.approx(0.30)}


def test_only_superseded_results_yield_nothing(tmp_path: Path):
    bt = tmp_path / "backtest"
    bt.mkdir()
    _write_results(
        bt, "STRAT_A-results.json", sharpe=0.90,
        finished="2026-05-01T00:00:00+00:00", superseded=True,
    )
    _write_results(
        bt, "STRAT_A-str-results.json", sharpe=0.80,
        finished="2026-06-01T00:00:00+00:00", superseded="true",
    )
    assert load_backtest_records(bt) == {}


def test_superseded_false_is_still_read(tmp_path: Path):
    bt = tmp_path / "backtest"
    bt.mkdir()
    _write_results(
        bt, "STRAT_A-results.json", sharpe=0.55,
        finished="2026-05-01T00:00:00+00:00", superseded=False,
    )
    assert load_backtest_records(bt)["STRAT_A"].sharpe_net == pytest.approx(0.55)
