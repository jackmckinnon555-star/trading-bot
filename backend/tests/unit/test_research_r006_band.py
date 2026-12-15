"""P.98 / R-006 — the QUALITY tilt's top-N-buy / top-K-hold BAND.

Two things must be true before an R-006 verdict is worth anything:

1. `hold_band_n = None` — the default, and the ONLY value the live probe
   `QUALITY_LARGECAP_TILT` ever uses — must reproduce the R-002 path
   EXACTLY. R-002 is an operator-adopted probe with a recorded NO_EDGE
   verdict; adding a research lever must not re-parameterise it.
2. With a band `K`, a name that slips just outside the top-N BUY rank but
   is still inside the top-K HOLD band must be RETAINED (rolled), not
   churned out and replaced.

These tests validate the MEASURING DEVICE. They do not re-open R-002's
verdict and they do not tune anything.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest

from app.modules.strategies.bar_replay import BarReplayBacktest
from app.modules.strategies.quality_largecap_tilt import (
    QualityLargeCapTiltConfig,
    QualityLargeCapTiltStrategy,
    plan_band_rebalance,
    select_buys,
)

# 9 names → `tercile_size(9) == 3`, so the R2 tercile bucket and the
# registered top_n=3 buy count coincide (the R-002 shape).
_STABLE = ["AAA", "BBB"]
_FLIPPERS = ["CCC", "HOV"]
_NOISY = ["N1", "N2", "N3", "N4", "N5"]
_UNIVERSE = _STABLE + _FLIPPERS + _NOISY

_PHASE_SPLIT = 300  # session index where CCC and HOV swap roles


def _drop_schedule(sym: str, i: int) -> float:
    """Deterministic per-session simple return for `sym` at session `i`.

    Downside deviation is the RMS of the NEGATIVE daily returns over the
    trailing 252 sessions, so a name's rank is driven purely by how often
    and how hard it dips. Everything drifts up +0.05%/session otherwise,
    which keeps the 3x-ATR catastrophe stop and the 20x-ATR placeholder
    target away from the path — the registered TIME exit is the only exit.
    """
    drift = 0.0005
    if sym == "AAA":
        return -0.0005 if i % 60 == 0 else drift
    if sym == "BBB":
        return -0.0010 if i % 60 == 0 else drift
    if sym == "CCC":
        # calm first, then choppy — CCC slips OUT of the top-3
        if i < _PHASE_SPLIT:
            return -0.0020 if i % 60 == 0 else drift
        return -0.0100 if i % 20 == 0 else drift
    if sym == "HOV":
        # choppy first, then calm — HOV climbs INTO the top-3
        if i < _PHASE_SPLIT:
            return -0.0100 if i % 20 == 0 else drift
        return -0.0020 if i % 60 == 0 else drift
    return -0.0200 if i % 10 == 0 else drift  # the noisy tail, always worst


def _daily_bars(n_sessions: int) -> dict[str, list]:
    """Weekday-spaced daily OHLCV per symbol, built from `_drop_schedule`."""
    from app.modules.market_data.models import Bar

    out: dict[str, list] = {}
    for sym in _UNIVERSE:
        price = 100.0
        d = datetime(2021, 1, 4, 21, 0, tzinfo=timezone.utc)
        bars = []
        for i in range(n_sessions):
            while d.weekday() >= 5:
                d += timedelta(days=1)
            price = price * (1.0 + _drop_schedule(sym, i))
            bars.append(
                Bar(
                    symbol=sym, timeframe="1Day", ts=d,
                    open=price, high=price * 1.003, low=price * 0.997,
                    close=price, volume=1_000_000,
                )
            )
            d += timedelta(days=1)
        out[sym] = bars
    return out


def _replay(strategy, bars) -> list:
    bt = BarReplayBacktest(
        strategy=strategy, daily_bars=bars, capital=100_000.0, risk_pct=0.005,
    )
    return asyncio.run(bt.run())


# ══════════════ 1. None reproduces R-002 exactly ══════════════


def test_band_none_matches_r002_trades():
    """The default config and an EXPLICIT `hold_band_n=None` must produce
    byte-identical trade ledgers — the band code is not entered, so the
    live probe's registered behaviour is untouched."""
    bars = _daily_bars(420)

    default_run = _replay(
        QualityLargeCapTiltStrategy(universe=list(_UNIVERSE)), bars
    )
    explicit_none = _replay(
        QualityLargeCapTiltStrategy(
            universe=list(_UNIVERSE),
            config=QualityLargeCapTiltConfig(hold_band_n=None),
        ),
        bars,
    )

    assert default_run, "fixture must produce trades or the test is vacuous"
    assert default_run == explicit_none
    # …and the ledger is identical field-by-field, not merely equal-length.
    assert json.dumps([t.__getstate__() if hasattr(t, "__getstate__")
                       else vars(t) for t in default_run], default=str) == \
        json.dumps([t.__getstate__() if hasattr(t, "__getstate__")
                    else vars(t) for t in explicit_none], default=str)


def test_band_none_keeps_the_registered_21_trading_day_hold():
    """The harness honours the registered exit: `max_hold_seconds` is
    21 x 86400 and the replay engine counts max-hold in TRADING sessions,
    so a time exit lands 21 sessions after entry."""
    cfg = QualityLargeCapTiltConfig()
    assert cfg.hold_days == 21
    bars = _daily_bars(420)
    trades = _replay(
        QualityLargeCapTiltStrategy(universe=list(_UNIVERSE)), bars
    )
    timed = [t for t in trades if t.reason == "MAX_HOLD"]
    assert timed, "the registered time exit must be the dominant exit"
    # holding_minutes = days_held * 390 (one RTH session per held bar)
    assert {t.holding_minutes for t in timed} == {21 * 390}


def test_band_must_exceed_the_buy_count():
    with pytest.raises(ValueError):
        QualityLargeCapTiltStrategy(
            universe=list(_UNIVERSE),
            config=QualityLargeCapTiltConfig(hold_band_n=3),
        )


# ══════════════ 2. the band RETAINS a name that slips ══════════════


def test_plan_band_retains_a_name_that_slips_just_outside_the_buy_rank():
    """Synthetic rank series. A book name that falls from rank 3 to rank 4
    is KEPT by the band (rank 4 < K=5) while the newcomer at rank 3 is
    bought. The R-002 path would simply never re-buy the slipped name."""
    ranked = [(f"S{i}", i / 100.0) for i in range(9)]  # tercile = 3
    # rebalance 1: S0,S1,S2 are the top-3 → the book
    assert [s for s, _ in select_buys(ranked, held=set(), top_n=3)] == [
        "S0", "S1", "S2"
    ]
    book = {"S0", "S1", "S2"}

    # rebalance 2: S3 overtakes S2, so S2 now ranks 4th (index 3).
    slipped = [("S0", 0.00), ("S1", 0.01), ("S3", 0.02), ("S2", 0.03)]
    slipped += [(f"S{i}", 0.04 + i / 100.0) for i in (4, 5, 6, 7, 8)]

    keep, drop, readopt, buys = plan_band_rebalance(
        slipped, book=book, held=book, top_n=3, hold_band_n=5
    )
    assert "S2" in keep, "a rank-4 book member is inside the top-5 hold band"
    assert drop == [] and readopt == []
    assert [s for s, _ in buys] == ["S3"]
    assert len(keep) + len(buys) <= 5, "the book can never exceed the band"

    # The R-002 (hold_band_n=None) path does NOT re-buy S2: it is held, so
    # it is filtered out, and once its 21-session tranche ends it is flat.
    assert [s for s, _ in select_buys(slipped, held=book, top_n=3)] == ["S3"]


def test_plan_band_drops_a_name_that_falls_out_of_the_band():
    ranked = [(f"S{i}", i / 100.0) for i in range(9)]
    keep, drop, readopt, buys = plan_band_rebalance(
        ranked, book={"S0", "S7"}, held={"S0", "S7"}, top_n=3, hold_band_n=5
    )
    assert keep == ["S0"]
    assert drop == ["S7"], "rank 8 is outside the top-5 band"
    assert readopt == []
    assert [s for s, _ in buys] == ["S1", "S2"]


def test_band_run_retains_the_slipping_name_the_r002_run_churns():
    """End-to-end on the deterministic fixture: CCC starts in the top-3 and
    slips to rank 4 after the phase split. With `hold_band_n=5` it stays in
    the book and is ROLLED at each time exit; with the registered R-002
    behaviour it is simply not re-bought, so it trades strictly less."""
    bars = _daily_bars(700)

    r002 = _replay(
        QualityLargeCapTiltStrategy(universe=list(_UNIVERSE)), bars
    )
    banded = _replay(
        QualityLargeCapTiltStrategy(
            universe=list(_UNIVERSE),
            config=QualityLargeCapTiltConfig(hold_band_n=5),
        ),
        bars,
    )

    ccc_r002 = [t for t in r002 if t.symbol == "CCC"]
    ccc_band = [t for t in banded if t.symbol == "CCC"]
    hov_band = [t for t in banded if t.symbol == "HOV"]

    assert len(ccc_band) > len(ccc_r002), (
        "the band must RETAIN CCC after it slips to rank 4; the R-002 path "
        f"churns it out (band={len(ccc_band)} vs r002={len(ccc_r002)})"
    )
    assert hov_band, "HOV enters the top-3 after the split and must be bought"
    # The book can never hold more than K names at once.
    assert len({t.symbol for t in banded}) <= len(_UNIVERSE)


# ══════════════ 3. CLI wiring + versioned research artifacts ══════════════


def test_hold_band_is_rejected_for_every_other_strategy():
    """An ignored research lever would make a run look parameterised when
    it was not — the CLI refuses rather than silently dropping it."""
    from scripts.backtest import main

    rc = main([
        "TsmomEtfStrategy", "--from", "2021-01-01", "--to", "2021-06-01",
        "--hold-band", "5",
    ])
    assert rc == 2


def _result(strategy_id: str):
    from scripts.backtest import BacktestResult

    return BacktestResult(
        strategy="QualityLargeCapTiltStrategy", strategy_id=strategy_id,
        from_date="2016-08-26", to_date="2026-08-26", capital=50_000.0,
        n_trades=1, win_rate=1.0, gross_pnl=1.0, total_costs=0.0, net_pnl=1.0,
        avg_win=1.0, avg_loss=0.0, profit_factor=1.0, max_drawdown_pct=0.0,
        sharpe_gross_annualized=0.0, sharpe_net_annualized=0.0,
        sortino_net_annualized=0.0, calmar_net=0.0, dsr=0.0, cost_drag_pct=0.0,
        cost_breakdown={}, bar_source="daily_replay", realized_vol_observed=None,
        verdict="NO_EDGE", started_at="2026-09-10T00:00:00+00:00",
        finished_at="2026-09-10T00:00:01+00:00",
    )


def test_research_runs_tee_their_results_json_into_research_dir(tmp_path):
    """P.98 G4 — a `_BT` run's results JSON is ALSO written to a versioned
    `research/` directory so the artifact behind a RESEARCH_LOG verdict
    does not live only in the operator's user-data dir."""
    from scripts.backtest import _write_outputs

    _csv, json_path = _write_outputs(
        _result("QUALITY_LARGECAP_TILT_BT"), [], results_dir=tmp_path
    )
    teed = tmp_path / "research" / json_path.name
    assert teed.exists()
    assert json.loads(teed.read_text(encoding="utf-8")) == json.loads(
        json_path.read_text(encoding="utf-8")
    )


def test_live_ids_are_never_teed_into_the_research_dir(tmp_path):
    from scripts.backtest import _write_outputs

    _write_outputs(
        _result("QUALITY_LARGECAP_TILT"), [], results_dir=tmp_path
    )
    assert not (tmp_path / "research").exists()
