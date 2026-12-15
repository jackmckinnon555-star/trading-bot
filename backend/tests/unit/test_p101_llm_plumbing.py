"""P.101 B1 — LLM cost plumbing found while evaluating the "news → trade" prompt.

  * LLM_EVENT spent under no feature name, never checked its own cap, and its
    `_persist_daily_spend` REPLACED today's per-feature spend dict with a flat
    0 — wiping every feature's record for the day.
  * It asked the model for absolute price levels on symbols the feed had no
    price for.
  * The prompt-cache marker compared a CHARACTER count to a TOKEN minimum
    (and the wrong minimum), so it never cached; the backtest assumed 70% hits.
  * `why_pnl` spent with no cap; the daily report named no feature.
"""
from __future__ import annotations

import inspect
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.db.repos.engine_state_repo import EngineStateRepo
from app.modules.market_data.anthropic_client import (
    MODEL_MIN_CACHEABLE_TOKENS,
    AnthropicClient,
    prompt_is_cacheable,
)
from app.modules.market_data.events import NewsEvent
from app.modules.strategies.base import PlatformCtx
from app.modules.strategies.llm_cost_governor import DEFAULT_FEATURE_CAPS_USD
from app.modules.strategies.llm_event import LLM_FEATURE, LlmEventStrategy


def _event(symbol="AAPL"):
    return NewsEvent(
        symbol=symbol, headline="Apple beats", summary="rev +18%",
        url="https://example/news", source="finnhub",
        published_at=datetime(2026, 9, 14, 14, 0, tzinfo=UTC), event_id="n-1",
    )


def _reply():
    return json.dumps({
        "direction": "BUY", "confidence": 0.72, "entry": 195.40, "stop": 191.49,
        "target": 203.22, "thesis": "beat", "risk_factors": ["priced in"],
    })


def _ctx(*, db=None, market_data=None, audit=None):
    anthropic = MagicMock()
    anthropic.available = True
    anthropic.synthesize = AsyncMock(return_value=_reply())
    return PlatformCtx(
        tenant_id="default", now=datetime.now(UTC), equity=100_000.0,
        open_positions={}, regime="BULL", market_data=market_data,
        anthropic=anthropic, finnhub=None, db=db, audit_logger=audit,
        event_router=MagicMock(),
    )


class _T:
    def skip(self, *a, **k):
        pass

    def note(self, *a, **k):
        pass


@pytest.mark.asyncio
async def test_llm_event_spends_under_its_feature():
    ctx = _ctx()
    await LlmEventStrategy()._handle_event(_event(), ctx, _T())
    assert ctx.anthropic.synthesize.call_args.kwargs["feature"] == LLM_FEATURE == "llm_event_strategy"


@pytest.mark.asyncio
async def test_a_thesis_no_longer_wipes_other_features_spend(db):
    today = datetime.now(UTC).date().isoformat()
    repo = EngineStateRepo(db)
    await repo.set("llm_spend_daily", {today: {"support_agent": 1.23}})
    await LlmEventStrategy()._handle_event(_event(), _ctx(db=db), _T())
    assert (await repo.get("llm_spend_daily")) == {today: {"support_agent": 1.23}}


@pytest.mark.asyncio
async def test_a_spent_feature_cap_skips_the_call(db):
    today = datetime.now(UTC).date().isoformat()
    await EngineStateRepo(db).set(
        "llm_spend_daily", {today: {"llm_event_strategy": DEFAULT_FEATURE_CAPS_USD["llm_event_strategy"]}}
    )
    audit = MagicMock(record=AsyncMock())
    ctx = _ctx(db=db, audit=audit)
    out = await LlmEventStrategy()._handle_event(_event(), ctx, _T())
    assert out is None
    ctx.anthropic.synthesize.assert_not_called()
    payload = audit.record.call_args.kwargs["payload"]
    assert payload["reason"] == "governor_cap"


@pytest.mark.asyncio
async def test_an_unreadable_spend_record_fails_closed():
    class _BadDB:
        pass

    ctx = _ctx(db=_BadDB())
    out = await LlmEventStrategy()._handle_event(_event(), ctx, _T())
    assert out is None
    ctx.anthropic.synthesize.assert_not_called()


@pytest.mark.asyncio
async def test_no_price_in_the_feed_means_no_call():
    md = SimpleNamespace(last_bar=lambda s: None, atr=lambda s: None)
    audit = MagicMock(record=AsyncMock())
    ctx = _ctx(market_data=md, audit=audit)
    out = await LlmEventStrategy()._handle_event(_event("ZZZZ"), ctx, _T())
    assert out is None
    ctx.anthropic.synthesize.assert_not_called()
    assert audit.record.call_args.kwargs["payload"]["reason"] == "no_price_context"


def test_feature_caps_still_sum_to_the_global_budget_and_cover_the_explainers():
    assert sum(DEFAULT_FEATURE_CAPS_USD.values()) == pytest.approx(250.0)
    assert DEFAULT_FEATURE_CAPS_USD["why_pnl"] > 0
    assert DEFAULT_FEATURE_CAPS_USD["journal_review"] > 0


def test_the_cache_marker_uses_the_models_token_minimum():
    assert MODEL_MIN_CACHEABLE_TOKENS == 4096
    assert prompt_is_cacheable("x" * 4000) is False      # ~1,143 tokens
    assert prompt_is_cacheable("x" * 15_000) is True     # ~4,286 tokens


@pytest.mark.asyncio
async def test_a_short_system_prompt_is_sent_without_a_cache_marker():
    c = AnthropicClient(api_key=None)
    c._available = True
    c._client = MagicMock()
    c._client.messages.create = AsyncMock(
        return_value=SimpleNamespace(content=[SimpleNamespace(text="ok")], usage=None)
    )
    from app.modules.strategies.llm.prompts import system_prompt

    await c.synthesize(system_prompt=system_prompt(), user_prompt="hi", use_cache=True)
    blocks = c._client.messages.create.call_args.kwargs["system"]
    assert "cache_control" not in blocks[0]


def test_the_backtest_does_not_assume_cache_hits_that_cannot_happen():
    from scripts.backtest import _effective_llm_cache_hit_rate

    assert _effective_llm_cache_hit_rate(None) == 0.0
    assert _effective_llm_cache_hit_rate(0.5) == 0.5


@pytest.mark.asyncio
async def test_the_daily_report_skips_its_narrative_when_the_budget_is_spent():
    from datetime import date

    from app.modules.notifier.daily_report import DailyReportBuilder

    anthropic = MagicMock(available=True)
    anthropic.synthesize = AsyncMock(return_value="narrative")

    async def _no():
        return False

    out = await DailyReportBuilder(anthropic=anthropic, budget_check=_no).build(
        trades=[], day=date(2026, 9, 14)
    )
    anthropic.synthesize.assert_not_called()
    assert out  # numeric fallback still produced a report


@pytest.mark.asyncio
async def test_why_pnl_is_governed():
    from app.api.analytics_stats import llm_feature_allowed

    # The recorder and the governor both key spend by the LOCAL date; a UTC
    # date fails this test every evening once UTC has rolled over.
    today = datetime.now().date().isoformat()

    class _Repo:
        async def get(self, k):
            return {today: {"why_pnl": DEFAULT_FEATURE_CAPS_USD["why_pnl"]}}

    assert await llm_feature_allowed(SimpleNamespace(engine_state_repo=_Repo()), "why_pnl") is False
    assert await llm_feature_allowed(SimpleNamespace(engine_state_repo=None), "why_pnl") is True


def test_lifespan_locks_the_recorder_and_enforces_the_feature_cap():
    from app import lifespan

    src = inspect.getsource(lifespan)
    assert "async with _spend_lock:" in src
    assert 'feature="llm_event_strategy"' in src
    assert not hasattr(LlmEventStrategy, "_persist_daily_spend")
