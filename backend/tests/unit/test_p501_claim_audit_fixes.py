"""Fixes for the gaps found by auditing p50.1's release notes (Sep 14).

  C46  a stored fixture backtest result was still served as EDGE_DETECTED
  C40  the support agent and Tier-4 self-refine treated an unreadable spend
       record as zero spend
  C72  the Performance-stats scan cap and its `scan_truncated` flag had no test
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest


# ─────────────────────────── C46 stored fixture verdict ───────────────────────────


def _write_result(d, name, **fields):
    payload = {"strategy": name, "verdict": "EDGE_DETECTED", "sharpe_net_annualized": 34.864, **fields}
    p = d / f"{name}-2021-01-01-2026-06-01-results.json"
    p.write_text(json.dumps(payload), encoding="utf-8")
    return p


def test_a_stored_fixture_edge_is_served_as_no_edge_and_the_file_is_untouched(tmp_path, monkeypatch):
    from app.api import backtest
    from app.modules.strategies.backtest_ids import cli_name_for

    monkeypatch.setattr(backtest, "_results_dir", lambda: tmp_path)
    path = _write_result(tmp_path, cli_name_for("PAIRS_STAT_ARB"), bar_source="pairs_replay")
    before = path.read_bytes()

    out = backtest._latest_result("PAIRS_STAT_ARB")

    assert out["verdict"] == "NO_EDGE"
    assert out["stored_verdict"] == "EDGE_DETECTED"
    assert "fixture" in out["verdict_note"]
    assert path.read_bytes() == before


def test_a_real_bar_edge_is_served_as_stored(tmp_path, monkeypatch):
    from app.api import backtest
    from app.modules.strategies.backtest_ids import cli_name_for

    monkeypatch.setattr(backtest, "_results_dir", lambda: tmp_path)
    _write_result(tmp_path, cli_name_for("RSI2_REVERSION"), bar_source="daily_replay")

    out = backtest._latest_result("RSI2_REVERSION")

    assert out["verdict"] == "EDGE_DETECTED"
    assert "stored_verdict" not in out


def test_every_fixture_source_is_regraded():
    from app.api.backtest import _regrade_fixture_verdict
    from app.modules.strategies.bar_replay import FIXTURE_BAR_SOURCES

    for src in FIXTURE_BAR_SOURCES:
        assert _regrade_fixture_verdict({"verdict": "EDGE_DETECTED", "bar_source": src})["verdict"] == "NO_EDGE"
    assert _regrade_fixture_verdict({"verdict": "NO_EDGE", "bar_source": "pairs_replay"}) == {
        "verdict": "NO_EDGE", "bar_source": "pairs_replay"
    }


# ─────────────────────────── C40 unreadable spend refuses ───────────────────────────


class _BrokenState:
    async def get(self, key):
        raise RuntimeError("database is locked")


class _EmptyState:
    async def get(self, key):
        return None


class _Gov:
    def __init__(self, action="OK", boom=False):
        self.action, self.boom = action, boom

    def decide(self, **_kw):
        if self.boom:
            raise ValueError("bad spend shape")
        return SimpleNamespace(action=self.action)


def _support_agent(state, gov):
    from app.modules.support_agent.agent import SupportAgent

    a = SupportAgent.__new__(SupportAgent)
    a.governor, a.engine_state_repo, a.feature = gov, state, "support_agent"
    return a


def _analyzer(state, gov):
    from app.modules.strategies.self_refine_analyzer import SelfRefineAnalyzer

    a = SelfRefineAnalyzer.__new__(SelfRefineAnalyzer)
    a.cost_governor, a.engine_state_repo = gov, state
    return a


@pytest.mark.asyncio
@pytest.mark.parametrize("build", [_support_agent, _analyzer])
async def test_an_unreadable_spend_record_refuses(build):
    assert await build(_BrokenState(), _Gov("OK"))._governor_action() == "DISABLE"


@pytest.mark.asyncio
@pytest.mark.parametrize("build", [_support_agent, _analyzer])
async def test_a_governor_that_cannot_decide_refuses(build):
    assert await build(_EmptyState(), _Gov(boom=True))._governor_action() == "DISABLE"


@pytest.mark.asyncio
@pytest.mark.parametrize("build", [_support_agent, _analyzer])
async def test_no_spend_recorded_yet_still_asks_the_governor(build):
    assert await build(_EmptyState(), _Gov("WARN"))._governor_action() == "WARN"


# ─────────────────────────── C72 stats scan cap ───────────────────────────


def _row(i, sid):
    exit_ = datetime(2026, 2, 2, 20, 0) + timedelta(minutes=i)
    return SimpleNamespace(
        id=i, signal_tags=[f"strat:{sid}"], entry_time=exit_ - timedelta(hours=2), exit_time=exit_,
        status="CLOSED", pnl=1.0, entry_price=100.0, qty=1, regime="BULL", source="PAPER", reason="TARGET",
    )


class _CapRepo:
    def __init__(self, n):
        self.n, self.limits = n, []

    async def list_recent(self, limit=2000):
        self.limits.append(limit)
        return [_row(i, "SOMETHING_ELSE") for i in range(min(self.n, limit))]


def _req(repo):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        trades_repo=repo, yfinance=None, settings=SimpleNamespace(mode="PAPER"),
    )))


@pytest.mark.asyncio
async def test_stats_scan_twenty_thousand_rows_and_say_when_the_cap_binds():
    from app.api.analytics_stats import strategy_stats

    full = _CapRepo(25_000)
    out = await strategy_stats(_req(full), strategy="RSI2_REVERSION", window="all")
    assert full.limits == [20_001]
    assert out["scan_truncated"] is True

    short = _CapRepo(300)
    out = await strategy_stats(_req(short), strategy="RSI2_REVERSION", window="all")
    assert out["scan_truncated"] is False
