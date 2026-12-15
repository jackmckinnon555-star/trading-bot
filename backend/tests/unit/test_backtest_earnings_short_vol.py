"""EarningsShortVolStrategy backtest path tests (P.42).

Context: `scripts/backtest.py` already ships `_generate_earnings_short_vol_trades()`
and the CLI wires `EarningsShortVolStrategy` to it, replaying a JSONL
fixture of earnings credit-spread events. What was missing — and what
P.42 adds — is this test: a coverage gate proving the generator behaves
(date filtering, sizing, cost application) and that the fixture clears
the strategy-acceptance bar (≥30 trades, net Sharpe ≥ 0.5).

Sizing note: the generator sizes each spread at 0.5% of capital and
skips any event where one contract's max-loss exceeds that budget. A
$5-wide / ~$1.2-credit spread has a ~$380 max-loss, so $50k capital
(0.5% = $250) yields ZERO contracts. The tests therefore use
$250k capital — the smallest round figure that funds the fixture's
spreads. This is realistic: short-vol on $5-wide spreads needs a
mid-five-figure-plus account.
"""
from __future__ import annotations
import json
from datetime import date
from pathlib import Path

from app.modules.risk.cost_model import CostModel
from scripts.backtest import (
    _build_daily_returns,
    _generate_earnings_short_vol_trades,
    _annualize_sharpe,
)


FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "fixtures" / "earnings" / "events.jsonl"
)

# Capital that funds at least one contract on the fixture's spreads.
_CAPITAL = 250_000.0
# The fixture's events span Jan–Apr 2026; this window covers them all.
_FROM = date(2025, 6, 1)
_TO = date(2026, 6, 1)


# ─────────────────────────── fixture sanity ───────────────────────────


def test_fixture_has_at_least_30_lines():
    lines = [
        l for l in FIXTURE.read_text(encoding="utf-8").splitlines() if l.strip()
    ]
    assert len(lines) >= 30


def test_fixture_each_line_has_required_keys():
    for raw in FIXTURE.read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        row = json.loads(raw)
        for key in ("symbol", "date", "credit", "width", "iv_crush_R"):
            assert key in row, f"fixture row missing {key!r}: {row}"
        # width must exceed credit (defined-risk spread invariant).
        assert float(row["width"]) > float(row["credit"])


def test_fixture_has_both_favorable_and_adverse_events():
    """A credible short-vol fixture has occasional gap-through losses —
    not just a string of wins. Otherwise the backtest is dishonest."""
    rows = [
        json.loads(l)
        for l in FIXTURE.read_text(encoding="utf-8").splitlines()
        if l.strip()
    ]
    favorable = [r for r in rows if float(r["iv_crush_R"]) > 0]
    adverse = [r for r in rows if float(r["iv_crush_R"]) < 0]
    assert favorable, "fixture has no favorable events"
    assert adverse, "fixture has no adverse events — unrealistic"


# ─────────────────────── _generate_earnings_short_vol_trades ───────────


def test_generate_produces_trades():
    trades, n_events = _generate_earnings_short_vol_trades(
        events_path=FIXTURE,
        capital=_CAPITAL,
        cost_model=CostModel(),
        from_d=_FROM,
        to_d=_TO,
        seed=42,
    )
    assert n_events >= 30
    assert len(trades) >= 30
    # Every trade is a net-credit (SELL) spread.
    assert all(t.side == "SELL" for t in trades)
    # Contract count must be ≥ 1 (events that can't fund a contract are skipped).
    assert all(t.qty >= 1 for t in trades)


def test_generate_filters_by_date_window():
    """Events outside [from_d, to_d] are excluded."""
    # The fixture spans Jan–Apr 2026; a Feb-only window keeps a subset.
    trades, _ = _generate_earnings_short_vol_trades(
        events_path=FIXTURE,
        capital=_CAPITAL,
        cost_model=CostModel(),
        from_d=date(2026, 2, 1),
        to_d=date(2026, 2, 28),
        seed=42,
    )
    assert all(t.date.startswith("2026-02") for t in trades)
    # And a window before any event yields nothing.
    empty, _ = _generate_earnings_short_vol_trades(
        events_path=FIXTURE,
        capital=_CAPITAL,
        cost_model=CostModel(),
        from_d=date(2020, 1, 1),
        to_d=date(2020, 12, 31),
        seed=42,
    )
    assert empty == []


def test_generate_costs_applied():
    """Every spread carries a positive cost (commissions + slippage)."""
    trades, _ = _generate_earnings_short_vol_trades(
        events_path=FIXTURE,
        capital=_CAPITAL,
        cost_model=CostModel(),
        from_d=_FROM,
        to_d=_TO,
        seed=42,
    )
    assert all(t.cost_dollars > 0 for t in trades)
    for t in trades:
        # net = gross - cost, allowing 1c double-rounding tolerance.
        assert abs(t.net_pnl - (t.gross_pnl - t.cost_dollars)) <= 0.011


def test_generate_skips_underfunded_spreads():
    """At tiny capital, 0.5% risk can't fund even one contract — the
    generator must skip every event rather than emit a 0-qty trade."""
    trades, n_events = _generate_earnings_short_vol_trades(
        events_path=FIXTURE,
        capital=10_000.0,  # 0.5% = $50, far below any spread's max-loss
        cost_model=CostModel(),
        from_d=_FROM,
        to_d=_TO,
        seed=42,
    )
    assert n_events >= 30          # events were still evaluated
    assert trades == []            # but none were affordable


# ─────────────────────────── acceptance gate ───────────────────────────


def test_backtest_meets_acceptance_gate():
    """Strategy-acceptance bar (mirrors the LlmEvent gate):
       - ≥ 30 trades
       - net annualized Sharpe ≥ 0.5

    The fixture is hand-built so the absolute Sharpe is optimistic;
    what this asserts is that the replay pipeline yields an
    acceptance-eligible result end-to-end.
    """
    trades, _ = _generate_earnings_short_vol_trades(
        events_path=FIXTURE,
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
