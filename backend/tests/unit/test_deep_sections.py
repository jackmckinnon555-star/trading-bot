"""P.83 — the deep-report payload builder + deterministic narrative."""
from __future__ import annotations

from datetime import date, datetime
from types import SimpleNamespace

import pytest

from app.modules.reports.deep_sections import (
    build_deep_sections,
    build_deterministic_narrative,
)


def _trade(i, sym, pnl, strat, reason="TARGET", regime="BULL"):
    return SimpleNamespace(
        id=i, symbol=sym, side="BUY", status="CLOSED", pnl=pnl,
        pnl_pct=pnl / 10_000, entry_price=100.0, exit_price=100.0 + pnl / 10,
        qty=10, stop_price=95.0, target_price=110.0, reason=reason,
        regime=regime, regime_at_entry=regime,
        signal_tags=[f"strat:{strat}"], slippage_bps=3.2,
        entry_time=datetime(2026, 7, 15, 14, 0),
        exit_time=datetime(2026, 7, 15, 19, 0),
        expected_edge_dollars=abs(pnl) * 1.5, expected_costs_dollars=2.0,
        cost_drag_bps=8.0,
    )


class _EqRepo:
    async def list_recent(self, limit=100):
        return [
            SimpleNamespace(
                ts=datetime(2026, 7, 13 + i, 15),
                account_equity=92_000 + i * 120, combined_pnl=None,
                spy_close=628 + i, qqq_close=560 + i,
            )
            for i in range(6)
        ]


class _StratRepo:
    async def latest_per_strategy(self, *, tenant_id):
        return {
            "ALPHA": SimpleNamespace(
                backtest_sharpe=0.45, sharpe=0.10,
                expected_vs_realized_sharpe_ratio=0.22, n_trades=12,
            ),
        }


class _ConvRepo:
    async def history_for_strategy(self, sid, *, tenant_id="default",
                                   limit=200):
        return [
            SimpleNamespace(status="PROVEN", proven=True, n=30,
                            ts=datetime(2026, 7, 18)),
            SimpleNamespace(status="UNLOCKED", proven=False, n=25,
                            ts=datetime(2026, 7, 14)),
        ]


_TRADES = [
    _trade(1, "IREN", 120.0, "ALPHA"),
    _trade(2, "ACHR", -60.0, "ALPHA", "STOP"),
    _trade(3, "AAPL", 80.0, "BETA"),
]


@pytest.mark.asyncio
async def test_full_build_produces_all_sections():
    deep = await build_deep_sections(
        cadence="weekly", period_start=date(2026, 7, 13),
        period_end=date(2026, 7, 19), trades=_TRADES,
        equity_repo=_EqRepo(), strategy_repo=_StratRepo(),
        conviction_repo=_ConvRepo(),
    )
    for key in ("attribution", "equity_svg", "strategy_pnl_svg", "winners",
                "losers", "realized_vs_backtest", "conviction", "slippage"):
        assert key in deep, key
    # Winners/losers carry the plain-English explanation.
    assert deep["winners"][0]["explanation"]
    # The honesty flag fires for realized << backtest.
    assert "optimistic" in deep["realized_vs_backtest"][0]["verdict"]
    # The in-period graduation transition is captured.
    conv = {c["strategy_id"]: c for c in deep["conviction"]}
    assert conv["ALPHA"]["transitions"][0]["to"] == "PROVEN"


@pytest.mark.asyncio
async def test_none_repos_omit_sections_without_raising():
    deep = await build_deep_sections(
        cadence="daily", period_start=date(2026, 7, 15),
        period_end=date(2026, 7, 15), trades=_TRADES,
    )
    assert "attribution" in deep
    assert "equity_svg" not in deep
    assert "realized_vs_backtest" not in deep
    assert "conviction" not in deep


@pytest.mark.asyncio
async def test_stats_only_on_long_cadences():
    many = [_trade(i, "IREN", 10.0 * ((-1) ** i), "ALPHA")
            for i in range(12)]
    weekly = await build_deep_sections(
        cadence="weekly", period_start=date(2026, 7, 13),
        period_end=date(2026, 7, 19), trades=many, equity_repo=_EqRepo(),
    )
    assert "stats" not in weekly
    monthly = await build_deep_sections(
        cadence="monthly", period_start=date(2026, 7, 1),
        period_end=date(2026, 7, 31), trades=many, equity_repo=_EqRepo(),
    )
    assert "stats" in monthly
    assert monthly["stats"][0]["strategy_id"] == "ALPHA"
    assert "psr_verdict" in monthly["stats"][0]


def test_narrative_contains_the_headline_numbers():
    deep = {
        "attribution": {
            "summary": {"n_trades": 3, "realized_pnl": 140.0,
                        "win_rate": 2 / 3, "profit_factor": 3.33,
                        "total_costs": 6.0},
            "by_strategy": [
                {"strategy_id": "ALPHA", "n": 2, "realized": 60.0},
                {"strategy_id": "BETA", "n": 1, "realized": 80.0},
            ],
            "by_reason": [{"reason": "TARGET", "n": 2}],
            "by_regime": [],
        },
    }
    text = build_deterministic_narrative(
        cadence="weekly", period_label="2026-W29",
        payload={"trades": 3}, deep=deep,
    )
    assert "$140.00" in text
    assert "3 trades" in text
    assert "TARGET" in text


def test_narrative_honest_on_empty_period():
    text = build_deterministic_narrative(
        cadence="monthly", period_label="2026-06", payload={}, deep={},
    )
    assert "No closed trades" in text


# ─────────────── P.85 — trend / vs-prior / risk / narrative ───────────────

from datetime import date as _date  # noqa: E402
from datetime import timedelta as _td  # noqa: E402

from app.modules.reports.deep_sections import (  # noqa: E402
    build_trend_row,
    collect_baseline_trend,
)


def _trend(*vals, current_last=True):
    rows = [
        {"label": f"P{i}", "n": 5, "realized": v, "win_rate": 0.6,
         "current": False}
        for i, v in enumerate(vals)
    ]
    if rows and current_last:
        rows[-1]["current"] = True
    return rows


@pytest.mark.asyncio
async def test_trend_rows_and_vs_prior_land_in_deep():
    trades = [_trade(1, "AAPL", 50.0, "RSI2_REVERSION")]
    deep = await build_deep_sections(
        cadence="weekly", period_start=_date(2026, 7, 13),
        period_end=_date(2026, 7, 19), trades=trades,
        trend_rows=_trend(100.0, 40.0, 110.0),
    )
    assert [r["realized"] for r in deep["trend"]] == [100.0, 40.0, 110.0]
    vs = deep["vs_prior"]
    assert vs["prior_label"] == "P1"
    assert abs(vs["realized_delta"] - 70.0) < 1e-9


@pytest.mark.asyncio
async def test_risk_section_dd_worst_day_and_streak():
    base = datetime(2026, 7, 13, 15, 0)
    trades = []
    # Day 1: +30; Day 2: two losses then a win (streak of 2).
    for i, (day, pnl) in enumerate(
        [(0, 30.0), (1, -10.0), (1, -5.0), (1, 8.0)]
    ):
        t = _trade(i, "AAPL", pnl, "RSI2_REVERSION")
        t.entry_time = base + _td(days=day)
        t.exit_time = base + _td(days=day, hours=2, minutes=i)
        trades.append(t)
    deep = await build_deep_sections(
        cadence="weekly", period_start=_date(2026, 7, 13),
        period_end=_date(2026, 7, 19), trades=trades,
        equity_repo=_EqRepo(), open_positions=3,
    )
    risk = deep["risk"]
    assert risk["worst_day"]["realized"] == -7.0
    assert risk["best_day"]["realized"] == 30.0
    assert risk["longest_losing_streak"] == 2
    assert risk["open_at_period_end"] == 3
    assert "max_drawdown_pct" in risk


@pytest.mark.asyncio
async def test_narrative_streak_and_vs_prior_lines():
    trades = [_trade(1, "AAPL", 50.0, "RSI2_REVERSION")]
    deep = await build_deep_sections(
        cadence="weekly", period_start=_date(2026, 7, 13),
        period_end=_date(2026, 7, 19), trades=trades,
        trend_rows=_trend(-20.0, 30.0, 40.0, 50.0),
    )
    narr = build_deterministic_narrative(
        cadence="weekly", period_label="2026-W29",
        payload={"deep": deep}, deep=deep,
    )
    assert "3rd consecutive profitable weekly period" in narr
    assert "versus the prior weekly" in narr


@pytest.mark.asyncio
async def test_collect_baseline_trend_buckets_periods():
    class _Repo:
        async def list_closed_between(self, *, start, end):
            mk = lambda d, pnl: SimpleNamespace(
                status="CLOSED", pnl=pnl, entry_time=datetime(
                    d.year, d.month, d.day, 15
                ),
            )
            return [
                mk(_date(2026, 7, 15), 10.0),   # current week (W29)
                mk(_date(2026, 7, 8), -4.0),    # prior week (W28)
                mk(_date(2026, 7, 8), 6.0),
            ]

    rows = await collect_baseline_trend(
        _Repo(), cadence="weekly",
        period_start=_date(2026, 7, 13), period_end=_date(2026, 7, 19),
    )
    assert len(rows) == 8              # TREND_K_BY_CADENCE["weekly"]
    assert rows[-1]["current"] is True
    assert rows[-1]["n"] == 1 and rows[-1]["realized"] == 10.0
    assert rows[-2]["n"] == 2 and abs(rows[-2]["realized"] - 2.0) < 1e-9
    assert all(not r["current"] for r in rows[:-1])


def test_build_trend_row_pure():
    row = build_trend_row("2026-W29", [
        SimpleNamespace(status="CLOSED", pnl=5.0),
        SimpleNamespace(status="CLOSED", pnl=-2.0),
        SimpleNamespace(status="OPEN", pnl=None),
    ], current=True)
    assert row == {
        "label": "2026-W29", "n": 2, "realized": 3.0,
        "win_rate": 0.5, "current": True,
    }


# ── P.94 review fixes ────────────────────────────────────────────────


def test_correlation_needs_genuinely_overlapping_trading_days():
    """Two strategies that never traded on the same day get no rho.

    Regression guard: the caller used to zero-fill every strategy across
    the union of all trading days before correlating. That both defeated
    the sample gate (a strategy with ONE trading day got a vector as long
    as the period) and manufactured a correlation almost entirely out of
    (0, 0) pairs for strategies whose activity never overlapped.
    """
    from app.modules.reports._p94_sections import build_correlation

    a_days = {f"2026-01-{d:02d}": 10.0 + d for d in range(1, 9)}
    # B trades on a disjoint set of days.
    b_days = {f"2026-02-{d:02d}": 5.0 - d for d in range(1, 9)}
    out = build_correlation({"A": a_days, "B": b_days})
    if out:  # a matrix may still render, but the pair must be blank
        grid = out["correlation_values"]
        labels = out["correlation_labels"]
        i, j = labels.index("A"), labels.index("B")
        assert grid[i][j] is None
        assert "correlation_worst" not in out


def test_correlation_reports_overlapping_pairs_with_their_sample():
    from app.modules.reports._p94_sections import build_correlation

    days = [f"2026-03-{d:02d}" for d in range(2, 12)]
    a = {d: float(i) for i, d in enumerate(days)}
    b = {d: float(i) * 2.0 for i, d in enumerate(days)}
    out = build_correlation({"A": a, "B": b})
    worst = out["correlation_worst"]
    assert worst["rho"] > 0.99          # perfectly co-moving
    assert worst["n_days"] == len(days)  # the sample travels with the rho


def test_single_trading_day_strategy_cannot_clear_the_gate():
    from app.modules.reports._p94_sections import build_correlation

    out = build_correlation(
        {"A": {"2026-04-01": 5.0}, "B": {"2026-04-01": -5.0}}
    )
    assert out == {}


def test_risk_breach_rows_carry_their_timestamp():
    """The model column is `breach_ts`; reading `ts` blanked every row."""
    import asyncio
    from datetime import datetime as _dt
    from types import SimpleNamespace

    from app.modules.reports._p94_sections import build_operational

    row = SimpleNamespace(
        breach_type="DAILY_LOSS", tier="FLATTEN", limit_value=-0.05,
        current_value=-0.06, action_taken="pause", strategy_id=None,
        breach_ts=_dt(2026, 5, 4, 14, 30),
    )

    class _RB:
        async def range(self, **_kw):
            return [row]

    out = asyncio.get_event_loop_policy().new_event_loop().run_until_complete(
        build_operational(
            period_start=_dt(2026, 5, 1).date(),
            period_end=_dt(2026, 5, 31).date(),
            risk_breaches_repo=_RB(),
        )
    )
    assert out["risk_breaches"][0]["ts"]
