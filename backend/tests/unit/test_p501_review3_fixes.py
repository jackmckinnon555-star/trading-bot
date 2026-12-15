"""Round-3 review fixes to the post-p50.1 source changes.

- The Support drawer's budget refusal ended a session with a status the
  agent_sessions CHECK constraint rejects, so the session stayed `active`.
- The LLM spend recorder wrote a fresh dict over a record it couldn't read,
  erasing the 30-day history every cap reads.
- A self-refine retry after an unreadable budget advanced the strategy
  rotation and wrote an audit row every 10 minutes.
- A stored result labelled "real" (an older parametric ledger) kept a green
  EDGE_DETECTED in the viewer and fed the promotion gate's backtest Sharpe.
- The "today" / "week" trade endpoints crashed on the new list filters.
"""

from __future__ import annotations

import json
import re
from datetime import date
from types import SimpleNamespace

import pytest

# ─────────────────────────── support session status ───────────────────────────


def _allowed_session_statuses() -> set[str]:
    from sqlalchemy import CheckConstraint

    from app.db.models import AgentSessionModel

    for arg in AgentSessionModel.__table_args__:
        if isinstance(arg, CheckConstraint) and arg.name == "ck_agent_sessions_status":
            return set(re.findall(r"'([a-z_]+)'", str(arg.sqltext)))
    raise AssertionError("ck_agent_sessions_status not found")


@pytest.mark.asyncio
async def test_a_budget_refused_session_ends_with_a_status_the_database_accepts():
    from app.modules.support_agent.agent_session import AgentSession

    class _Anthropic:
        available = True
        calls = 0

        async def messages_create_with_tools(self, **_kw):
            self.calls += 1

    async def _refuse():
        return False

    anthropic = _Anthropic()
    out = await AgentSession(
        anthropic_client=anthropic, system_prompt="s", request_text="r", budget_check=_refuse,
    ).run()
    assert out.status in _allowed_session_statuses()
    assert "budget" in out.summary
    assert anthropic.calls == 0


# ─────────────────────────── spend recorder ───────────────────────────


class _State:
    def __init__(self, value=None, *, read_error=False):
        self.value = value
        self.read_error = read_error
        self.sets = []

    async def get(self, key):
        if self.read_error:
            raise RuntimeError("database is locked")
        return self.value

    async def set(self, key, value):
        self.sets.append((key, value))


@pytest.mark.asyncio
async def test_an_unreadable_spend_record_is_never_overwritten():
    from app.modules.strategies.llm_cost_governor import record_daily_spend

    state = _State(read_error=True)
    ok = await record_daily_spend(state, feature="why_pnl", usd=0.01, today=date(2026, 9, 14))
    assert ok is False
    assert state.sets == []


@pytest.mark.asyncio
async def test_a_spend_record_that_is_not_a_dict_is_kept_aside():
    # Round 4: such a record holds no history, and every cap reads it as zero
    # spend, so it is copied aside and counting starts again.
    from app.modules.strategies.llm_cost_governor import record_daily_spend

    state = _State(value="corrupt")
    ok = await record_daily_spend(state, feature="why_pnl", usd=0.01, today=date(2026, 9, 14))
    assert ok is True
    assert state.sets[0] == ("llm_spend_daily_corrupt", "corrupt")
    assert state.sets[1] == ("llm_spend_daily", {"2026-09-14": {"why_pnl": 0.01}})


@pytest.mark.asyncio
async def test_a_missing_spend_record_starts_empty_and_keeps_history():
    from app.modules.strategies.llm_cost_governor import record_daily_spend

    fresh = _State(value=None)
    assert await record_daily_spend(fresh, feature="why_pnl", usd=0.02, today=date(2026, 9, 14))
    assert fresh.sets == [("llm_spend_daily", {"2026-09-14": {"why_pnl": 0.02}})]

    history = {"2026-09-01": {"daily_report": 0.5}}
    kept = _State(value=history)
    assert await record_daily_spend(kept, feature="why_pnl", usd=0.02, today=date(2026, 9, 14))
    saved = kept.sets[0][1]
    assert saved["2026-09-01"] == {"daily_report": 0.5}
    assert saved["2026-09-14"] == {"why_pnl": 0.02}


# ─────────────────────────── self-refine retry ───────────────────────────


class _Audit:
    def __init__(self):
        self.rows = []

    async def record(self, *, action, user, payload):
        self.rows.append(action)


class _Gov:
    def __init__(self, action="OK"):
        self.action = action

    def decide(self, *, daily_spend, feature=None, as_of=None):
        return SimpleNamespace(action=self.action, cumulative_usd=0.0)


class _FlakyState:
    def __init__(self):
        self.broken = True

    async def get(self, key):
        if self.broken:
            raise RuntimeError("database is locked")
        return {}


def _analyzer(state, gov, audit):
    from app.modules.strategies.self_refine_analyzer import SelfRefineAnalyzer

    a = SelfRefineAnalyzer.__new__(SelfRefineAnalyzer)
    a.cost_governor, a.engine_state_repo, a.audit_logger = gov, state, audit
    return a


@pytest.mark.asyncio
async def test_repeated_unreadable_budget_retries_write_one_audit_row_per_streak():
    audit = _Audit()
    state = _FlakyState()
    a = _analyzer(state, _Gov("DISABLE"), audit)
    for _ in range(3):
        s = await a.run_once()
        assert s.budget_unavailable is True
    assert audit.rows == ["LLM_SELF_REFINE_SKIPPED_BUDGET_UNAVAILABLE"]

    # A readable record ends the streak; the next unreadable one is recorded.
    state.broken = False
    s = await a.run_once()
    assert s.budget_unavailable is False
    state.broken = True
    await a.run_once()
    assert audit.rows == [
        "LLM_SELF_REFINE_SKIPPED_BUDGET_UNAVAILABLE",
        "LLM_SELF_REFINE_DISABLED_BY_GOVERNOR",
        "LLM_SELF_REFINE_SKIPPED_BUDGET_UNAVAILABLE",
    ]


@pytest.mark.asyncio
async def test_a_budget_retry_reuses_its_focus_instead_of_advancing_the_rotation():
    from app.modules.strategies.self_refine_analyzer import NO_REFINE_RETRY, run_refine_cycle

    class _Dispatcher:
        def __init__(self):
            self.ticks = 0

        async def tick(self):
            self.ticks += 1
            return SimpleNamespace(focus_strategy=f"S{self.ticks}")

    class _Analyzer:
        def __init__(self, unavailable):
            self.unavailable = list(unavailable)
            self.focuses = []

        async def run_once(self, *, focus_strategy=None):
            self.focuses.append(focus_strategy)
            return SimpleNamespace(budget_unavailable=self.unavailable.pop(0))

    d = _Dispatcher()
    an = _Analyzer([True, True, False, False])
    retry = NO_REFINE_RETRY
    for _ in range(4):
        _s, retry = await run_refine_cycle(d, an, retry=retry)
    assert an.focuses == ["S1", "S1", "S1", "S2"]
    assert d.ticks == 2
    assert retry is NO_REFINE_RETRY


@pytest.mark.asyncio
async def test_a_retry_with_no_focus_still_counts_as_a_retry():
    from app.modules.strategies.self_refine_analyzer import NO_REFINE_RETRY, run_refine_cycle

    class _Dispatcher:
        ticks = 0

        async def tick(self):
            self.ticks += 1
            return SimpleNamespace(focus_strategy=None)

    class _Analyzer:
        async def run_once(self, *, focus_strategy=None):
            return SimpleNamespace(budget_unavailable=True)

    d = _Dispatcher()
    _s, retry = await run_refine_cycle(d, _Analyzer())
    assert retry is None and retry is not NO_REFINE_RETRY
    await run_refine_cycle(d, _Analyzer(), retry=retry)
    assert d.ticks == 1


# ─────────────────────────── "real" label ───────────────────────────


def test_a_stored_real_label_edge_is_served_as_no_edge():
    from app.api.backtest import _regrade_fixture_verdict

    out = _regrade_fixture_verdict({"verdict": "EDGE_DETECTED", "bar_source": "real"})
    assert out["verdict"] == "NO_EDGE"
    assert out["stored_verdict"] == "EDGE_DETECTED"
    assert "older build" in out["verdict_note"]


def test_a_real_label_result_does_not_feed_the_promotion_backtest_sharpe(tmp_path):
    from app.modules.strategies.track_record_writer import load_backtest_records

    (tmp_path / "A-results.json").write_text(
        json.dumps({
            "strategy_id": "RSI2_REVERSION", "sharpe_net_annualized": 3.0,
            "bar_source": "real", "finished_at": "2026-01-01T00:00:00+00:00",
        }),
        encoding="utf-8",
    )
    (tmp_path / "B-results.json").write_text(
        json.dumps({
            "strategy_id": "DONCHIAN_SWING", "sharpe_net_annualized": 0.9,
            "bar_source": "daily_replay", "finished_at": "2026-01-01T00:00:00+00:00",
        }),
        encoding="utf-8",
    )
    records = load_backtest_records(tmp_path)
    assert "RSI2_REVERSION" not in records
    assert "DONCHIAN_SWING" in records


# ─────────────────────────── trade window endpoints ───────────────────────────


def test_the_today_and_window_endpoints_pass_the_new_filters_explicitly():
    import inspect

    from app.api import trades

    for fn in (trades.trades_today, trades.trades_window):
        src = inspect.getsource(fn)
        assert "strategy=None" in src and "source=None" in src, fn.__name__
