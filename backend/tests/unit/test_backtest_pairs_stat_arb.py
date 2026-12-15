"""PairsStatArbStrategy backtest path tests (P.42).

P.42 adds the PairsStatArb backtest — fixture + generator + this test.
Unlike the synthetic win-rate path, `_generate_pairs_stat_arb_trades`
is a genuine bar-by-bar replay: it runs the REAL Engle-Granger
cointegration test and the REAL Kalman hedge filter from
`app.modules.signals.factors`, then trades a frozen-hedge mean-
reversion rule on a rolling-window spread z-score.

The fixture (`tests/fixtures/pairs/pairs.jsonl`, built by
`scripts/gen_pairs_fixture.py`) carries 12 pairs:
  * 10 genuinely cointegrated (stationary OU spread),
  * of which 3 take a structural break in the trading window so the
    loss path is exercised,
  * 2 non-cointegrated decoys (independent random walks) that the
    Engle-Granger gate must reject.
"""
from __future__ import annotations
import json
from datetime import date
from pathlib import Path

from app.modules.risk.cost_model import CostModel
from app.modules.signals.factors.cointegration import (
    engle_granger_test,
    is_cointegrated,
)
from scripts.backtest import (
    _annualize_sharpe,
    _build_daily_returns,
    _generate_pairs_stat_arb_trades,
)


FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "fixtures" / "pairs" / "pairs.jsonl"
)

_CAPITAL = 50_000.0
_FROM = date(2025, 1, 1)
_TO = date(2027, 1, 1)
_SCAN_BARS = 250


def _load_fixture() -> list[dict]:
    return [
        json.loads(l)
        for l in FIXTURE.read_text(encoding="utf-8").splitlines()
        if l.strip()
    ]


# ─────────────────────────── fixture sanity ───────────────────────────


def test_fixture_has_pairs():
    rows = _load_fixture()
    assert len(rows) >= 10


def test_fixture_each_pair_has_required_keys():
    for row in _load_fixture():
        for key in ("y_symbol", "x_symbol", "start_date",
                    "y_closes", "x_closes"):
            assert key in row, f"pair missing {key!r}"
        assert len(row["y_closes"]) == len(row["x_closes"])
        assert len(row["y_closes"]) > _SCAN_BARS + 10


def test_fixture_has_cointegrated_and_decoy_pairs():
    """The fixture must carry both genuinely-cointegrated pairs and
    non-cointegrated decoys — otherwise the Engle-Granger gate is
    never exercised on a true negative."""
    rows = _load_fixture()
    coint = [r for r in rows if r.get("_cointegrated")]
    decoy = [r for r in rows if not r.get("_cointegrated")]
    assert len(coint) >= 8
    assert len(decoy) >= 1


def test_fixture_cointegration_labels_are_accurate():
    """Ground-truth `_cointegrated` label must agree with the actual
    Engle-Granger verdict on the scan window — the fixture isn't
    lying about which pairs are cointegrated."""
    for row in _load_fixture():
        res = engle_granger_test(
            row["y_closes"][:_SCAN_BARS], row["x_closes"][:_SCAN_BARS]
        )
        verdict = is_cointegrated(res, threshold=0.05)
        assert verdict == bool(row.get("_cointegrated")), (
            f"{row['y_symbol']}: label={row.get('_cointegrated')} "
            f"but Engle-Granger p={res.p_value:.4f}"
        )


def test_fixture_has_structural_break_pairs():
    """At least one cointegrated pair carries a structural break so the
    backtest's loss path is genuinely exercised."""
    rows = _load_fixture()
    assert any(r.get("_has_break") for r in rows)


# ─────────────────── _generate_pairs_stat_arb_trades ───────────────────


def test_generate_produces_trades():
    trades, n_pairs = _generate_pairs_stat_arb_trades(
        pairs_path=FIXTURE,
        capital=_CAPITAL,
        cost_model=CostModel(),
        from_d=_FROM,
        to_d=_TO,
        seed=42,
    )
    assert len(trades) >= 30
    # Only cointegrated pairs trade; the 2 decoys are gated out.
    assert n_pairs >= 6
    assert n_pairs <= 10


def test_generate_skips_non_cointegrated_decoys():
    """The decoy pairs (PAIR11/PAIR12 — independent random walks) must
    never appear in the trade ledger: the Engle-Granger gate rejects
    them before any replay."""
    trades, _ = _generate_pairs_stat_arb_trades(
        pairs_path=FIXTURE,
        capital=_CAPITAL,
        cost_model=CostModel(),
        from_d=_FROM,
        to_d=_TO,
        seed=42,
    )
    traded_symbols = {t.symbol for t in trades}
    decoys = {
        f"{r['y_symbol']}/{r['x_symbol']}"
        for r in _load_fixture()
        if not r.get("_cointegrated")
    }
    assert traded_symbols.isdisjoint(decoys)


def test_generate_costs_applied():
    """Every pair trade carries a positive 2-leg cost."""
    trades, _ = _generate_pairs_stat_arb_trades(
        pairs_path=FIXTURE,
        capital=_CAPITAL,
        cost_model=CostModel(),
        from_d=_FROM,
        to_d=_TO,
        seed=42,
    )
    assert all(t.cost_dollars > 0 for t in trades)
    for t in trades:
        assert abs(t.net_pnl - (t.gross_pnl - t.cost_dollars)) <= 0.011


def test_generate_filters_by_date_window():
    """A window before any trade date yields nothing."""
    trades, _ = _generate_pairs_stat_arb_trades(
        pairs_path=FIXTURE,
        capital=_CAPITAL,
        cost_model=CostModel(),
        from_d=date(2020, 1, 1),
        to_d=date(2020, 12, 31),
        seed=42,
    )
    assert trades == []


def test_generate_exercises_loss_path():
    """The structural-break pairs must produce at least one genuine
    losing trade — the frozen-hedge replay is not a guaranteed-win
    model."""
    trades, _ = _generate_pairs_stat_arb_trades(
        pairs_path=FIXTURE,
        capital=_CAPITAL,
        cost_model=CostModel(),
        from_d=_FROM,
        to_d=_TO,
        seed=42,
    )
    losers = [t for t in trades if t.net_pnl < 0]
    assert losers, "no losing trades — the loss path is untested"


# ─────────────────────────── acceptance gate ───────────────────────────


def test_backtest_meets_acceptance_gate():
    """Strategy-acceptance bar (mirrors the LlmEvent / EarningsShortVol
    gates):
       - >= 30 trades
       - net annualized Sharpe >= 0.5

    The fixture is curated (genuinely-cointegrated pairs with a few
    structural breaks) so the absolute Sharpe is optimistic; what this
    asserts is that the Engle-Granger + Kalman replay pipeline yields
    an acceptance-eligible result end-to-end.
    """
    trades, _ = _generate_pairs_stat_arb_trades(
        pairs_path=FIXTURE,
        capital=_CAPITAL,
        cost_model=CostModel(),
        from_d=_FROM,
        to_d=_TO,
        seed=42,
    )
    assert len(trades) >= 30

    daily_net, _equity = _build_daily_returns(trades, _CAPITAL, gross=False)
    sharpe_net = _annualize_sharpe(daily_net)
    assert sharpe_net >= 0.5, f"net Sharpe {sharpe_net:.2f} below 0.5 gate"
