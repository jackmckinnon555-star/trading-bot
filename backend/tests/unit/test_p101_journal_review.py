"""P.101 G — the journal review: counts everywhere, suppression below n=5,
estimated marks kept out, skipped proposals deduped with no counterfactual,
and structurally unable to change anything the engine does."""
from __future__ import annotations

import ast
import pathlib
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.modules.analytics import journal_review as jr


def _t(i, *, entry, hold_min=60, pnl=10.0, reason="TARGET", sym="AAPL", sid="RSI2_REVERSION",
       slip=None, xslip=None, rt=None, note=None):
    return SimpleNamespace(
        id=i, symbol=sym, side="BUY", qty=10, entry_time=entry, exit_time=entry + timedelta(minutes=hold_min),
        entry_price=100.0, exit_price=100.0 + pnl / 10, stop_price=99.0, target_price=102.0, pnl=pnl,
        pnl_pct=pnl / 1000, reason=reason, signal_tags=[f"strat:{sid}"], regime="BULL",
        slippage_bps=slip, exit_slippage_bps=xslip, realized_slippage_bps_round_trip=rt, note=note,
        status="CLOSED", source="PAPER", max_hold_seconds=3600,
    )


def _base(day, hour=14, minute=0):
    return datetime(2026, 9, day, hour, minute)          # naive UTC (10:00 ET)


def test_statistics_are_suppressed_below_five_trades():
    trades = [_t(i, entry=_base(1 + i), pnl=5.0) for i in range(4)]
    out = jr.review_trades(trades, mode="PAPER")
    assert out["n_trades"] == 4
    assert out["summary"] == {"n": 4, "suppressed": True, "win_rate": None, "avg_pnl": None, "total_pnl": None}
    assert out["header"].startswith("Hypotheses to pre-register")


def test_estimated_and_orphan_exits_are_counted_but_excluded():
    trades = [_t(i, entry=_base(1 + i)) for i in range(6)]
    trades.append(_t(90, entry=_base(10), pnl=-900.0, reason="CLOSE_EST"))
    trades.append(_t(91, entry=_base(11), pnl=-900.0, reason="ORPHAN_RECOVERED"))
    out = jr.review_trades(trades, mode="PAPER")
    assert out["n_trades"] == 6
    assert out["excluded"] == {"estimated_mark": 1, "orphan_recovered": 1}
    assert out["summary"]["win_rate"] == 1.0


def test_same_day_reentry_after_a_stop_is_found():
    d = 2
    trades = [
        _t(1, entry=_base(d, 14), hold_min=20, pnl=-50.0, reason="STOP"),
        _t(2, entry=_base(d, 15), pnl=-40.0, reason="STOP"),          # re-entry, same ET day
        _t(3, entry=_base(d + 1, 14), pnl=30.0),                       # next day — not a re-entry
    ]
    f = {x["key"]: x for x in jr.review_trades(trades, mode="PAPER")["findings"]}
    rows = {r["label"]: r for r in f["same_day_reentry"]["rows"]}
    assert rows["re-entries"]["n"] == 1 and rows["all other trades"]["n"] == 2


def test_after_loss_hold_time_streaks_and_slippage_are_separate():
    pnls = [-10, 20, -5, -5, -5, 30, 40, -1, 2, 3]
    trades = [_t(i, entry=_base(1 + i), hold_min=10 if i % 2 else 200, pnl=float(p),
                 slip=1.0 + i, xslip=2.0 if i < 3 else None, rt=3.0 if i < 6 else None)
              for i, p in enumerate(pnls)]
    out = jr.review_trades(trades, mode="PAPER")
    f = {x["key"]: x for x in out["findings"]}
    after = {r["label"]: r for r in f["after_loss"]["rows"]}
    assert after["after a loss"]["n"] == 5 and after["all trades"]["n"] == 10
    holds = {r["label"]: r["n"] for r in f["hold_time"]["rows"]}
    assert holds["< 30 min"] == 5 and holds["2 h – 1 day"] == 5
    assert f["streaks"]["longest_losing"] == 3 and f["streaks"]["longest_winning"] == 2
    assert f["slippage"]["entry"]["n"] == 10 and f["slippage"]["entry"]["median_bps"] == 5.5
    assert f["slippage"]["exit"] == {"n": 3, "median_bps": None, "suppressed": True}
    assert f["slippage"]["round_trip"]["n"] == 6
    assert f["entry_hour"]["basis"] == "entry time"


def test_notes_are_verbatim_and_worst_trades_are_explained():
    trades = [_t(i, entry=_base(1 + i), pnl=float(i - 3), note=("chased the open" if i == 1 else None))
              for i in range(6)]
    out = jr.review_trades(trades, mode="PAPER")
    assert out["notes"] == [{"trade_id": 1, "symbol": "AAPL", "exit_date": "2026-09-02", "pnl": -2.0,
                             "note": "chased the open"}]
    assert [w["trade_id"] for w in out["worst_trades"]] == [0, 1, 2]
    assert all(w["narrative"] for w in out["worst_trades"])


def test_missed_opportunities_are_deduped_counts_with_no_counterfactual():
    ts = _base(3, 15)

    def row(minute, sym="MSFT", reason="conviction_gate: observing", mode="PAPER"):
        return SimpleNamespace(ts=ts + timedelta(minutes=minute), payload_json={"payload": {
            "strategy_id": "RSI2_REVERSION", "symbol": sym, "side": "BUY", "reason": reason, "mode": mode}})

    rows = [row(0), row(5), row(10, sym="NVDA", reason="executor_blocked:paper_ceiling"),
            row(12, mode="LIVE"), SimpleNamespace(ts=ts - timedelta(days=30), payload_json={"payload": {}})]
    out = jr.missed_opportunities(rows, mode="PAPER", since=_base(1).replace(tzinfo=None))
    assert out["n"] == 2 and out["counterfactual"] is None and out["other_mode_rows"] == 1
    assert {r["reason"] for r in out["by_reason"]} == {"conviction_gate", "executor_blocked"}


@pytest.mark.asyncio
async def test_live_without_an_anchor_reports_it(monkeypatch):
    from app.modules.analytics import account_equity

    monkeypatch.setattr(account_equity, "own_book_anchor", AsyncMock(return_value=(None, "all_time")))
    state = SimpleNamespace(settings=SimpleNamespace(mode="LIVE"), trades_repo=SimpleNamespace(),
                            engine_state_repo=None)
    out = await jr.build_journal_review(state, n=20)
    assert out["status"] == "anchor_missing"


@pytest.mark.asyncio
async def test_build_caps_n_and_scopes_to_the_mode(monkeypatch):
    from app.modules.analytics import account_equity

    monkeypatch.setattr(account_equity, "own_book_anchor", AsyncMock(return_value=(None, "all_time")))
    calls = {}

    class _Repo:
        async def own_closed_trades_since(self, *, source, since=None):
            calls["source"] = source
            return [_t(i, entry=_base(1 + (i % 25))) for i in range(250)]

    state = SimpleNamespace(settings=SimpleNamespace(mode="paper"), trades_repo=_Repo(), engine_state_repo=None,
                            audit_repo=None)
    out = await jr.build_journal_review(state, n=999)
    assert calls["source"] == "PAPER" and out["requested_n"] == 200 and out["n_trades"] == 200


@pytest.mark.asyncio
async def test_the_ai_summary_is_optional_and_governed():
    from app.api.analytics_stats import journal_review_narrative

    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(anthropic=None)))
    with pytest.raises(HTTPException) as ei:
        await journal_review_narrative(req)
    assert ei.value.status_code == 503


def test_the_journal_module_cannot_change_the_engine():
    src = pathlib.Path(jr.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} | {
        n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    mods = [n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module]
    assert "PendingReviewRepo" not in names and not any("pending_review" in m for m in mods)
    assert not any("param_tuner" in m for m in mods) and "param_tuner" not in src
    assert ".set(" not in src                                        # no engine_state writes
    assert not [m for m in mods if m.startswith(("app.modules.executor", "app.modules.risk"))]
