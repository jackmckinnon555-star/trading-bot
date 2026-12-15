"""Unit tests for the P.25 P&L attribution aggregators.

Drives the pure-functional aggregators in
`app/modules/analytics/attribution.py` with tiny synthetic trade rows
(SimpleNamespace, no DB). Covers:

  * empty input  → no_data
  * single closed trade → single-row by_strategy / by_regime / by_reason
  * mixed wins + losses → win_rate, avg_win, avg_loss, profit_factor,
    edge_capture_pct
  * rare-reason bucketing → OTHER bucket when share < 3%
  * by_hour ET conversion across UTC midnight
  * daily_series gap-fill across a missing day
  * top_contributors keeps winners + losers disjoint
"""
from __future__ import annotations
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app.modules.analytics.attribution import (
    build_attribution,
    by_hour,
    by_reason,
    by_regime,
    by_strategy,
    daily_series,
    summary,
    top_contributors,
)


def _trade(
    *,
    id_: int = 1,
    symbol: str = "AAPL",
    side: str = "BUY",
    pnl: float | None = 1.0,
    status: str = "CLOSED",
    entry_time: datetime | None = None,
    regime_at_entry: str | None = "BULL",
    reason: str | None = "TARGET",
    strategy: str | None = "MOMENTUM_V2",
    expected_edge: float | None = 1.5,
    expected_costs: float = 0.2,
    cost_drag_bps: float | None = 8.0,
) -> SimpleNamespace:
    tags = [f"strat:{strategy}"] if strategy else []
    return SimpleNamespace(
        id=id_,
        symbol=symbol,
        side=side,
        pnl=pnl,
        status=status,
        entry_time=entry_time
        or datetime(2026, 4, 28, 14, 30, tzinfo=timezone.utc),
        regime=regime_at_entry,
        regime_at_entry=regime_at_entry,
        reason=reason,
        signal_tags=tags,
        expected_edge_dollars=expected_edge,
        expected_costs_dollars=expected_costs,
        cost_drag_bps=cost_drag_bps,
    )


# ─────────────────────────── empty ───────────────────────────


def test_empty_returns_no_data():
    out = build_attribution([])
    assert out["status"] == "no_data"
    assert out["summary"]["n_trades"] == 0
    assert out["by_strategy"] == []
    assert out["by_regime"] == []


# ─────────────────────────── summary ───────────────────────────


def test_summary_basic_math():
    rows = [
        _trade(id_=1, pnl=10.0, expected_edge=12.0, expected_costs=2.0),
        _trade(id_=2, pnl=-4.0, expected_edge=5.0, expected_costs=1.5),
        _trade(id_=3, pnl=6.0, expected_edge=8.0, expected_costs=1.0),
    ]
    s = summary(rows)
    assert s["n_trades"] == 3
    assert s["realized_pnl"] == 12.0
    assert s["total_costs"] == 4.5
    assert s["net_pnl"] == 12.0 - 4.5
    assert s["expected_edge_total"] == 25.0
    assert abs(s["edge_capture_pct"] - (12.0 / 25.0)) < 1e-9
    assert abs(s["win_rate"] - 2 / 3) < 1e-9
    assert s["avg_win"] == 8.0
    assert s["avg_loss"] == -4.0
    assert abs(s["profit_factor"] - (16.0 / 4.0)) < 1e-9


def test_summary_handles_open_trades_separately():
    rows = [
        _trade(id_=1, pnl=10.0),
        _trade(id_=2, pnl=3.0, status="OPEN"),
    ]
    s = summary(rows)
    assert s["n_trades"] == 1  # only closed counts toward realized
    assert s["realized_pnl"] == 10.0
    assert s["unrealized_pnl"] == 3.0
    assert s["gross_pnl"] == 13.0


def test_summary_edge_capture_none_when_no_expected_edge():
    rows = [_trade(id_=1, pnl=10.0, expected_edge=None)]
    s = summary(rows)
    assert s["edge_capture_pct"] is None
    assert s["expected_edge_total"] == 0.0


def test_summary_profit_factor_none_when_only_wins():
    rows = [_trade(id_=1, pnl=10.0), _trade(id_=2, pnl=5.0)]
    s = summary(rows)
    # gross_losses_abs == 0 → infinite, exposed as None to frontend.
    assert s["profit_factor"] is None


# ─────────────────────────── by_strategy ───────────────────────────


def test_by_strategy_groups_by_signal_tag():
    rows = [
        _trade(id_=1, pnl=10.0, strategy="MOMENTUM_V2"),
        _trade(id_=2, pnl=-3.0, strategy="MOMENTUM_V2"),
        _trade(id_=3, pnl=20.0, strategy="CALENDAR_SEASONALITY"),
    ]
    out = by_strategy(rows)
    assert {r["strategy_id"] for r in out} == {"MOMENTUM_V2", "CALENDAR_SEASONALITY"}
    cs = next(r for r in out if r["strategy_id"] == "CALENDAR_SEASONALITY")
    assert cs["n"] == 1
    assert cs["realized"] == 20.0
    mv = next(r for r in out if r["strategy_id"] == "MOMENTUM_V2")
    assert mv["realized"] == 7.0
    assert abs(mv["win_rate"] - 0.5) < 1e-9


def test_by_strategy_unknown_when_no_strat_tag():
    rows = [_trade(id_=1, pnl=5.0, strategy=None)]
    out = by_strategy(rows)
    assert out[0]["strategy_id"] == "UNKNOWN"


# ─────────────────────────── by_regime ───────────────────────────


def test_by_regime_uses_entry_regime_first():
    rows = [
        _trade(id_=1, pnl=10.0, regime_at_entry="BULL"),
        _trade(id_=2, pnl=-3.0, regime_at_entry="CHOPPY"),
        _trade(id_=3, pnl=4.0, regime_at_entry="BULL"),
    ]
    out = by_regime(rows)
    bull = next(r for r in out if r["regime"] == "BULL")
    assert bull["n"] == 2 and bull["realized"] == 14.0
    choppy = next(r for r in out if r["regime"] == "CHOPPY")
    assert choppy["realized"] == -3.0


# ─────────────────────────── by_reason ───────────────────────────


def test_by_reason_buckets_rare_reasons_into_other():
    """When a reason has ≤ 3 trades AND < 3% share, it gets grouped
    under OTHER. That keeps the table readable on a busy paper week."""
    rows = (
        [_trade(id_=i, pnl=1.0, reason="TARGET") for i in range(50)]
        + [_trade(id_=100, pnl=-2.0, reason="STOP_ATR")]
        + [_trade(id_=101, pnl=-5.0, reason="MANUAL_RECONCILED")]
    )
    out = by_reason(rows)
    reasons = {r["reason"] for r in out}
    # TARGET stays (96% share). MANUAL_RECONCILED + STOP_ATR drop into
    # OTHER because each is a single row (~2% share each).
    assert "TARGET" in reasons
    assert "OTHER" in reasons
    other = next(r for r in out if r["reason"] == "OTHER")
    assert other["n"] == 2
    assert abs(other["realized"] - (-7.0)) < 1e-9


def test_by_reason_keeps_common_reasons():
    rows = [_trade(id_=i, pnl=1.0, reason="TARGET") for i in range(7)] + [
        _trade(id_=i + 10, pnl=-1.0, reason="STOP_ATR") for i in range(3)
    ]
    out = by_reason(rows)
    reasons = {r["reason"] for r in out}
    # STOP_ATR has 3 rows / 30% share — stays distinct.
    assert "STOP_ATR" in reasons
    assert "TARGET" in reasons


def test_by_reason_empty_input():
    assert by_reason([]) == []


# ─────────────────────────── by_hour ───────────────────────────


def test_by_hour_buckets_by_et_hour():
    # 14:30 UTC = 10:30 ET (EDT, DST). 18:00 UTC = 14:00 ET.
    rows = [
        _trade(
            id_=1,
            pnl=1.0,
            entry_time=datetime(2026, 6, 15, 14, 30, tzinfo=timezone.utc),
        ),
        _trade(
            id_=2,
            pnl=2.0,
            entry_time=datetime(2026, 6, 15, 14, 45, tzinfo=timezone.utc),
        ),
        _trade(
            id_=3,
            pnl=3.0,
            entry_time=datetime(2026, 6, 15, 18, 0, tzinfo=timezone.utc),
        ),
    ]
    out = by_hour(rows)
    hours = {r["hour_et"]: r for r in out}
    assert hours[10]["n"] == 2 and hours[10]["realized"] == 3.0
    assert hours[14]["n"] == 1 and hours[14]["realized"] == 3.0


def test_by_hour_handles_naive_datetimes_as_utc():
    rows = [
        _trade(
            id_=1,
            pnl=1.0,
            entry_time=datetime(2026, 6, 15, 14, 30),  # naive → assumed UTC
        ),
    ]
    out = by_hour(rows)
    assert out[0]["hour_et"] == 10  # 14:30 UTC = 10:30 ET (EDT)


# ─────────────────────────── daily_series ───────────────────────────


def test_daily_series_gap_fills_missing_days():
    rows = [
        _trade(
            id_=1,
            pnl=10.0,
            entry_time=datetime(2026, 4, 28, 14, 30, tzinfo=timezone.utc),
        ),
        _trade(
            id_=2,
            pnl=-3.0,
            entry_time=datetime(2026, 4, 30, 14, 30, tzinfo=timezone.utc),
        ),
    ]
    out = daily_series(rows)
    dates = [r["date"] for r in out]
    # Gap-fill: 28th, 29th (gap), 30th — the helper inserts a 0-row 29th.
    assert dates == ["2026-04-28", "2026-04-29", "2026-04-30"]
    apr29 = next(r for r in out if r["date"] == "2026-04-29")
    assert apr29["realized"] == 0.0


def test_daily_series_empty_input():
    assert daily_series([]) == []


# ─────────────────────────── top_contributors ───────────────────────────


def test_top_contributors_winners_and_losers_disjoint():
    rows = [
        _trade(id_=1, pnl=100.0),
        _trade(id_=2, pnl=80.0),
        _trade(id_=3, pnl=60.0),
        _trade(id_=4, pnl=-50.0),
        _trade(id_=5, pnl=-70.0),
    ]
    winners, losers = top_contributors(rows, n=3)
    win_ids = {w["id"] for w in winners}
    los_ids = {l["id"] for l in losers}
    assert win_ids.isdisjoint(los_ids)
    assert all(w["pnl"] > 0 for w in winners)
    assert all(l["pnl"] < 0 for l in losers)


def test_top_contributors_handles_short_list():
    """When < N trades exist we still return whatever winners/losers
    there are without duplicates."""
    rows = [
        _trade(id_=1, pnl=10.0),
        _trade(id_=2, pnl=-5.0),
    ]
    winners, losers = top_contributors(rows, n=3)
    assert len(winners) == 1
    assert len(losers) == 1
    assert winners[0]["id"] != losers[0]["id"]


# ─────────────────────────── compose ───────────────────────────


def test_build_attribution_full_shape():
    rows = [
        _trade(id_=1, pnl=10.0, strategy="MOMENTUM_V2"),
        _trade(id_=2, pnl=-3.0, strategy="CALENDAR_SEASONALITY"),
    ]
    out = build_attribution(rows)
    assert out["status"] == "ok"
    for k in (
        "summary",
        "by_strategy",
        "by_regime",
        "by_reason",
        "by_hour",
        "daily_series",
        "top_winners",
        "top_losers",
    ):
        assert k in out
    assert out["summary"]["n_trades"] == 2
    assert len(out["by_strategy"]) == 2


# ─────────────── P.85 — by_symbol / by_weekday / hold_time ───────────────

from app.modules.analytics.attribution import (  # noqa: E402
    by_symbol,
    by_weekday,
    hold_time_stats,
)


def test_by_symbol_groups_and_ranks_by_abs_contribution():
    trades = [
        _trade(id_=1, symbol="AAPL", pnl=10.0),
        _trade(id_=2, symbol="AAPL", pnl=-4.0),
        _trade(id_=3, symbol="NVDA", pnl=100.0),
        _trade(id_=4, symbol="LCID", pnl=-50.0),
    ]
    rows = by_symbol(trades)
    assert [r["symbol"] for r in rows] == ["NVDA", "LCID", "AAPL"]
    aapl = rows[2]
    assert aapl["n"] == 2 and aapl["wins"] == 1
    assert abs(aapl["realized"] - 6.0) < 1e-9


def test_by_symbol_respects_top_cap():
    trades = [
        _trade(id_=i, symbol=f"SYM{i}", pnl=float(i)) for i in range(1, 12)
    ]
    assert len(by_symbol(trades, top=5)) == 5


def test_by_weekday_buckets_by_et_entry_day():
    # 2026-04-28 was a Tuesday; 2026-05-01 a Friday.
    tue = datetime(2026, 4, 28, 14, 30, tzinfo=timezone.utc)
    fri = datetime(2026, 5, 1, 14, 30, tzinfo=timezone.utc)
    rows = by_weekday([
        _trade(id_=1, pnl=5.0, entry_time=tue),
        _trade(id_=2, pnl=-2.0, entry_time=tue),
        _trade(id_=3, pnl=7.0, entry_time=fri),
    ])
    assert [r["weekday"] for r in rows] == ["Tue", "Fri"]
    assert rows[0]["n"] == 2 and abs(rows[0]["realized"] - 3.0) < 1e-9


def test_hold_time_stats_buckets_and_medians():
    base = datetime(2026, 4, 28, 14, 0, tzinfo=timezone.utc)
    t1 = _trade(id_=1, pnl=5.0, entry_time=base)
    t1.exit_time = base + timedelta(minutes=30)          # < 1h
    t2 = _trade(id_=2, pnl=-3.0, entry_time=base)
    t2.exit_time = base + timedelta(hours=2)             # 1-4h
    t3 = _trade(id_=3, pnl=9.0, entry_time=base)
    t3.exit_time = base + timedelta(days=2)              # 1-3d
    stats = hold_time_stats([t1, t2, t3])
    assert stats["n"] == 3
    assert stats["median_hold_s"] == 2 * 3600.0
    assert [b["bucket"] for b in stats["buckets"]] == ["< 1h", "1–4h", "1–3d"]
    assert stats["buckets"][2]["realized"] == 9.0


def test_hold_time_stats_empty_and_missing_exit():
    t = _trade(id_=1, pnl=5.0)  # factory sets no exit_time
    assert hold_time_stats([t])["n"] == 0
    assert hold_time_stats([])["n"] == 0


def test_build_attribution_carries_new_dimensions():
    out = build_attribution([_trade(id_=1, pnl=5.0)])
    assert out["by_symbol"][0]["symbol"] == "AAPL"
    assert "by_weekday" in out and "hold_time" in out
