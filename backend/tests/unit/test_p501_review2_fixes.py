"""Fixes for the review of the claim-audit fixes (Sep 14).

  backtest viewer   a stored synthetic-ledger EDGE_DETECTED was still green;
                    superseded result files were served
  self-refine       an unreadable spend record was audited as "spend cap
                    reached" and cost a full 6h cycle
  support agent     refusals that came from an unreadable record were labelled
                    as a reached cap; /health said OK at $0.00; the chat
                    session loop never checked its budget at all
  baseline report   the AI narrative never checked its $5 cap
  stats             `scan_truncated` was set on any 20,000-row table, even when
                    the window was fully scanned
  kill switch       the HEALTH frame counted close orders sent as "closed" and
                    didn't say whether the flatten was confirmed
  trades API        the strategy page filtered the whole book's newest 200
                    rows in the browser
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest


# ─────────────────────────── backtest viewer ───────────────────────────


@pytest.mark.parametrize("src", ["synthetic_fallback", "synthetic_realvol", "synthetic", "", None])
def test_a_stored_edge_without_real_bars_is_served_as_no_edge(src):
    from app.api.backtest import _regrade_fixture_verdict

    out = _regrade_fixture_verdict({"verdict": "EDGE_DETECTED", "bar_source": src})
    assert out["verdict"] == "NO_EDGE"
    assert out["stored_verdict"] == "EDGE_DETECTED"
    assert out["verdict_note"]


@pytest.mark.parametrize("src", ["daily_replay"])
def test_a_real_bar_edge_is_left_alone(src):
    from app.api.backtest import _regrade_fixture_verdict

    data = {"verdict": "EDGE_DETECTED", "bar_source": src}
    assert _regrade_fixture_verdict(data) == data


def test_a_superseded_newest_result_is_skipped_for_the_one_before_it(tmp_path, monkeypatch):
    from app.api import backtest
    from app.modules.strategies.backtest_ids import cli_name_for

    monkeypatch.setattr(backtest, "_results_dir", lambda: tmp_path)
    name = cli_name_for("CALENDAR_SEASONALITY")
    older = tmp_path / f"{name}-2021-01-01-2026-06-01-results.json"
    older.write_text(json.dumps({"verdict": "NO_EDGE", "bar_source": "daily_replay", "tag": "older"}), encoding="utf-8")
    newer = tmp_path / f"{name}-2025-04-30-2026-04-30-results.json"
    newer.write_text(json.dumps({"verdict": "EDGE_DETECTED", "bar_source": "real", "superseded": True}), encoding="utf-8")
    os.utime(older, (1_000_000, 1_000_000))
    os.utime(newer, (2_000_000, 2_000_000))

    out = backtest._latest_result("CALENDAR_SEASONALITY")
    assert out["tag"] == "older"


# ─────────────────────────── shared fakes ───────────────────────────


class _BrokenState:
    async def get(self, key):
        raise RuntimeError("database is locked")


class _EmptyState:
    async def get(self, key):
        return None


class _Gov:
    def __init__(self, action="OK"):
        self.action = action

    def decide(self, **_kw):
        return SimpleNamespace(action=self.action, cumulative_usd=12.5)


class _Audit:
    def __init__(self):
        self.rows = []

    async def record(self, *, action, user, payload):
        self.rows.append((action, payload))


# ─────────────────────────── self-refine ───────────────────────────


def _analyzer(state, gov, audit):
    from app.modules.strategies.self_refine_analyzer import SelfRefineAnalyzer

    a = SelfRefineAnalyzer.__new__(SelfRefineAnalyzer)
    a.cost_governor, a.engine_state_repo, a.audit_logger = gov, state, audit
    return a


@pytest.mark.asyncio
async def test_self_refine_names_an_unreadable_record_and_asks_for_a_retry():
    audit = _Audit()
    summary = await _analyzer(_BrokenState(), _Gov("OK"), audit).run_once()
    assert summary.governor_action == "DISABLE"
    assert summary.budget_unavailable is True
    assert audit.rows[0][0] == "LLM_SELF_REFINE_SKIPPED_BUDGET_UNAVAILABLE"
    assert audit.rows[0][1]["reason"].startswith("spend record unreadable")


@pytest.mark.asyncio
async def test_self_refine_still_reports_a_reached_cap_as_one():
    audit = _Audit()
    summary = await _analyzer(_EmptyState(), _Gov("DISABLE"), audit).run_once()
    assert summary.budget_unavailable is False
    assert audit.rows[0] == ("LLM_SELF_REFINE_DISABLED_BY_GOVERNOR", {"reason": "spend cap reached"})


# ─────────────────────────── support agent ───────────────────────────


def _support_agent(state, gov, audit):
    from app.modules.support_agent.agent import SupportAgent

    a = SupportAgent.__new__(SupportAgent)
    a.governor, a.engine_state_repo, a.feature, a.audit = gov, state, "support_agent", audit
    return a


@pytest.mark.asyncio
async def test_support_agent_labels_an_unreadable_record():
    audit = _Audit()
    res = await _support_agent(_BrokenState(), _Gov("OK"), audit).diagnose(question="why?")
    assert res.ok is False and res.parse_error == "LLM budget unavailable"
    assert audit.rows[0][0] == "SUPPORT_AGENT_BUDGET_UNAVAILABLE"

    audit = _Audit()
    res = await _support_agent(_EmptyState(), _Gov("DISABLE"), audit).propose_patch(bug_report="x")
    assert res.refused_reason == "governor_disabled"
    assert audit.rows[0][0] == "SUPPORT_AGENT_DISABLED_BY_GOVERNOR"


def _request(**state):
    base = dict(settings=SimpleNamespace(mode="PAPER"))
    base.update(state)
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(**base)))


@pytest.mark.asyncio
async def test_support_health_reports_an_unreadable_record_instead_of_ok_at_zero():
    from app.api.support import support_health

    out = await support_health(_request(llm_cost_governor=_Gov("OK"), engine_state_repo=_BrokenState()))
    assert out["governor_action"] == "DISABLE"
    assert out["governor_error"].startswith("spend record unreadable")
    assert out["feature_spend_usd"] is None

    out = await support_health(_request(llm_cost_governor=_Gov("OK"), engine_state_repo=_EmptyState()))
    assert out["governor_action"] == "OK" and out["governor_error"] is None
    assert out["feature_spend_usd"] == 12.5


class _NoSessions:
    async def create(self, **_kw):
        raise AssertionError("a refused session must not be created")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "state,gov,reason",
    [(_BrokenState(), _Gov("OK"), "llm_budget_unavailable"), (_EmptyState(), _Gov("DISABLE"), "llm_budget_cap_reached")],
)
async def test_a_support_session_is_refused_when_the_budget_refuses(state, gov, reason):
    from app.api.support import SessionStartRequest, start_session

    audit = _Audit()
    req = _request(
        anthropic=SimpleNamespace(available=True), llm_cost_governor=gov, engine_state_repo=state,
        agent_session_repo=_NoSessions(), audit_logger=audit,
    )
    out = await start_session(SessionStartRequest(request_text="help"), req)
    assert out["ok"] is False and out["reason"] == reason
    assert audit.rows[0][0] == "SUPPORT_AGENT_SESSION_REFUSED_BY_BUDGET"


class _CountingAnthropic:
    available = True

    def __init__(self):
        self.calls = 0

    async def messages_create_with_tools(self, **_kw):
        self.calls += 1
        return None


@pytest.mark.asyncio
async def test_a_session_loop_stops_before_a_call_the_budget_refuses():
    from app.modules.support_agent.agent_session import AgentSession

    anthropic = _CountingAnthropic()

    async def _refuse():
        return False

    out = await AgentSession(
        anthropic_client=anthropic, system_prompt="s", request_text="r", budget_check=_refuse,
    ).run()
    assert out.status == "aborted"
    assert anthropic.calls == 0


# ─────────────────────────── baseline report narrative ───────────────────────────


class _NarrativeAnthropic:
    available = True

    def __init__(self):
        self.calls = 0

    async def synthesize(self, **_kw):
        self.calls += 1
        return "A desk note."


async def _generate(db, tmp_path, anthropic, budget_check):
    from app.db.repos.baseline_book_repo import BaselineBookRepo
    from app.db.repos.baseline_report_repo import BaselineReportRepo
    from app.db.repos.baseline_trade_repo import BaselineTradeRepo
    from app.modules.baseline.weekly_report import generate_baseline_report

    return await generate_baseline_report(
        period_kind="WEEKLY", book_repo=BaselineBookRepo(db), trade_repo=BaselineTradeRepo(db),
        report_repo=BaselineReportRepo(db), anthropic=anthropic, capital_tiers=[5_000.0],
        sleeve_equity=10_000.0, artifacts_root=tmp_path / "baseline_reports", budget_check=budget_check,
    )


@pytest.mark.asyncio
async def test_the_baseline_narrative_respects_its_budget(db, tmp_path):
    async def _no():
        return False

    async def _boom():
        raise RuntimeError("database is locked")

    async def _yes():
        return True

    for check, expect_calls in ((_no, 0), (_boom, 0), (_yes, 1)):
        anthropic = _NarrativeAnthropic()
        env = await _generate(db, tmp_path, anthropic, check)
        assert anthropic.calls == expect_calls
        assert (env.narrative_md is None) == (expect_calls == 0)


# ─────────────────────────── stats truncation ───────────────────────────


def _row(i, day):
    exit_ = day + timedelta(minutes=i)
    return SimpleNamespace(
        id=i, signal_tags=["strat:SOMETHING_ELSE"], entry_time=exit_ - timedelta(hours=2), exit_time=exit_,
        status="CLOSED", pnl=1.0, entry_price=100.0, qty=1, regime="BULL", source="PAPER", reason="TARGET",
    )


class _Repo:
    def __init__(self, n, day):
        self.n, self.day = n, day

    async def list_recent(self, limit=2000):
        return [_row(-i, self.day) for i in range(min(self.n, limit))]


def _stats_req(repo):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        trades_repo=repo, yfinance=None, settings=SimpleNamespace(mode="PAPER"),
    )))


@pytest.mark.asyncio
async def test_a_fully_scanned_window_is_not_reported_truncated():
    from app.api.analytics_stats import strategy_stats

    old = datetime(2026, 2, 2, 20, 0)
    out = await strategy_stats(_stats_req(_Repo(25_000, old)), strategy="RSI2_REVERSION", window="1w")
    assert out["scan_truncated"] is False           # every scanned row predates the week

    out = await strategy_stats(_stats_req(_Repo(20_000, old)), strategy="RSI2_REVERSION", window="all")
    assert out["scan_truncated"] is False           # exactly at the cap: nothing was cut

    out = await strategy_stats(_stats_req(_Repo(25_000, old)), strategy="RSI2_REVERSION", window="all")
    assert out["scan_truncated"] is True


# ─────────────────────────── kill switch frame ───────────────────────────


@pytest.mark.asyncio
async def test_the_kill_frame_says_whether_the_flatten_is_confirmed():
    from tests.unit.test_kill_switch import _FakeAlpaca, _FakeBroadcaster

    from app.modules.executor.kill_switch import KillSwitch

    bc = _FakeBroadcaster()
    await KillSwitch(alpaca=_FakeAlpaca(positions_after_close=[[]]), broadcaster=bc).engage(reason="frame_test")
    frame = next(p for t, p in bc.published if t == "HEALTH" and p.get("event") == "KILL_SWITCH")
    assert {"complete", "unverified", "own_rows"} <= set(frame)
    assert isinstance(frame["complete"], bool)
    log_line = next(p for t, p in bc.published if t == "LOGS")
    assert "close orders" in log_line["message"] and "closed 2 positions" not in log_line["message"]


# ─────────────────────────── trades API strategy filter ───────────────────────────


def test_the_strategy_tag_pattern_escapes_like_wildcards():
    from app.db.repos.trades_repo import strategy_tag_pattern

    assert strategy_tag_pattern("RSI2_REVERSION") == '%"strat:RSI2\\_REVERSION"%'


@pytest.mark.asyncio
async def test_unified_rows_filter_by_strategy_and_source_in_sql(db):
    from app.db.models import TradeModel
    from app.db.repos.trades_repo import TradesRepo

    now = datetime.utcnow()
    rows = [
        ("strat:RSI2_REVERSION", "PAPER", 1),
        ("strat:RSI2XREVERSION", "PAPER", 2),     # `_` must not act as a wildcard
        ("strat:ORB_BREAKOUT", "PAPER", 3),
        ("strat:RSI2_REVERSION", "LIVE", 4),
    ]
    async with db.session() as s:
        for tag, src, h in rows:
            s.add(TradeModel(symbol="SPY", side="BUY", entry_time=now - timedelta(hours=h), entry_price=1.0,
                             qty=1, status="CLOSED", source=src, signal_tags=[tag, "regime:BULL"]))
        await s.commit()

    got = await TradesRepo(db).list_recent_unified(include_baseline=False, strategy="RSI2_REVERSION", source="PAPER")
    assert [(r.signal_tags[0], r.source) for r in got] == [("strat:RSI2_REVERSION", "PAPER")]

    got = await TradesRepo(db).list_recent_unified(include_baseline=False, strategy="RSI2_REVERSION")
    assert sorted(r.source for r in got) == ["LIVE", "PAPER"]
