"""P.98 A4 — the executor says WHY it refused, and the orchestrator counts it.

`executor_returned_none` was the largest proposal-skip bucket in every
window and carried no information: three paths in `_submit_inner` returned
None without setting `last_block_reasons` (a wide-spread skip, a broker
submit failure, a persist failure), and an executor that RAISED left no
audit row at all — only a log line. These tests pin the reason on each path,
the audited exception class, and the per-reason counter behind
`/api/health/summary`'s `proposal_skips_since_boot`.

Nothing here changes a gate: the wide-spread skip, the submit failure and
the persist failure all still refuse exactly as before.
"""
from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.modules.executor.paper import PaperExecutor
from app.modules.market_data.models import Quote
from app.modules.strategies.base import BracketSpec, SizeHint, TradeProposal
from app.modules.strategies.orchestrator import StrategyOrchestrator, _skip_bucket

from tests.unit.test_paper_bracket_leg_close import _BracketAlpaca
from tests.unit.test_paper_bracket_leg_close import _plan as _bracket_plan


class _Trades:
    """Minimal TradesRepo double: `insert` can be made to fail."""

    def __init__(self, *, insert_raises: Exception | None = None) -> None:
        self.insert_raises = insert_raises
        self.rows: list[dict] = []

    async def insert(self, payload):
        if self.insert_raises is not None:
            raise self.insert_raises
        self.rows.append(payload)
        return len(self.rows)

    async def list_open(self, source=None):
        return []

    async def update_fields(self, *a, **kw):
        return None


def _executor(alpaca, trades) -> PaperExecutor:
    return PaperExecutor(
        alpaca=alpaca, trades=trades, slippage=MagicMock(), mode="PAPER"
    )


async def _submit(ex) -> object:
    return await ex.submit(
        _bracket_plan("BUY"), signal_score=0.7, signal_tags=["t"]
    )


# ───────────────────── the three silent None paths ─────────────────────


@pytest.mark.asyncio
async def test_wide_spread_skip_records_its_reason():
    class _Wide(_BracketAlpaca):
        async def get_quote(self, symbol):
            # A blown-out book: the P.70.B marketable-limit gate skips.
            return Quote(symbol="AAPL", ts=datetime.now(UTC), bid=90.0, ask=110.0)

    ex = _executor(_Wide(), _Trades())
    assert await _submit(ex) is None
    assert len(ex.last_block_reasons) == 1
    assert ex.last_block_reasons[0].startswith("wide_spread:")


@pytest.mark.asyncio
async def test_broker_submit_failure_records_the_exception_class():
    class _Boom(_BracketAlpaca):
        async def submit_bracket(self, req):
            raise RuntimeError("alpaca said no: order 12345 rejected")

    ex = _executor(_Boom(), _Trades())
    assert await _submit(ex) is None
    assert ex.last_block_reasons == ["broker_submit_failed:RuntimeError"]
    # The broker's MESSAGE is never surfaced — it can echo request detail.
    assert "12345" not in "".join(ex.last_block_reasons)


@pytest.mark.asyncio
async def test_persist_failure_records_its_reason():
    ex = _executor(
        _BracketAlpaca(), _Trades(insert_raises=ValueError("db is locked"))
    )
    assert await _submit(ex) is None
    assert ex.last_block_reasons == ["persist_failed:ValueError"]


@pytest.mark.asyncio
async def test_reasons_reset_between_submits():
    """A later successful submit must not inherit the previous refusal."""

    class _Boom(_BracketAlpaca):
        fail = True

        async def submit_bracket(self, req):
            if _Boom.fail:
                raise RuntimeError("nope")
            return await super().submit_bracket(req)

    trades = _Trades()
    ex = _executor(_Boom(), trades)
    assert await _submit(ex) is None
    assert ex.last_block_reasons
    _Boom.fail = False
    assert await _submit(ex) is not None
    assert ex.last_block_reasons == []


# ───────────────── the orchestrator side: audit + counters ─────────────────


def _proposal() -> TradeProposal:
    return TradeProposal(
        strategy_id="TEST",
        tenant_id="default",
        symbol="AAPL",
        side="BUY",
        size_hint=SizeHint.by_equity_pct(0.005),
        bracket=BracketSpec(
            entry_price=100.0, stop_price=98.0, target_price=104.0,
            max_hold_seconds=3600,
        ),
        rationale="t",
        confidence=0.6,
    )


class _Audit:
    def __init__(self) -> None:
        self.rows: list[tuple[str, dict]] = []

    async def record(self, *, action, user, payload):
        self.rows.append((action, payload))


@pytest.mark.asyncio
async def test_submit_exception_is_audited():
    """A raising executor used to leave NO audit row — the skip was invisible
    to the DecisionFeed and to the counter."""
    audit = _Audit()
    o = StrategyOrchestrator(
        tenant_id="default", market_data=MagicMock(), sizer=MagicMock(),
        executor=MagicMock(), kill_switch=MagicMock(killed=False),
        broadcaster=None, audit_logger=audit, anthropic=None, finnhub=None,
        edgar=None, db=None, regime_history=None, tick_seconds=5.0,
        rth_only=False,
    )
    await o._audit_skip(_proposal(), reason="executor_exception:KeyError")
    assert audit.rows and audit.rows[0][0] == "STRATEGY_PROPOSAL_SKIPPED"
    assert audit.rows[0][1]["reason"] == "executor_exception:KeyError"
    assert o.skip_counts["executor_exception"] == 1


@pytest.mark.parametrize(
    "reason,bucket",
    [
        ("executor_returned_none", "executor_returned_none"),
        ("executor_exception:KeyError", "executor_exception"),
        # The executor_blocked bucket keeps its SECOND segment — that split
        # (paper_ceiling vs wide_spread vs live_lock) is the operator's answer.
        ("executor_blocked:paper_ceiling:position_value:34854>cap:8498",
         "executor_blocked:paper_ceiling"),
        ("executor_blocked:wide_spread:120bps>100", "executor_blocked:wide_spread"),
        ("conviction_gate: observing — no proven edge yet", "conviction_gate"),
        ("symbol_already_open", "symbol_already_open"),
        ("", "unknown"),
    ],
)
def test_skip_counts_bucket_by_reason(reason, bucket):
    assert _skip_bucket(reason) == bucket


@pytest.mark.asyncio
async def test_skip_counts_accumulate_per_bucket():
    o = StrategyOrchestrator(
        tenant_id="default", market_data=MagicMock(), sizer=MagicMock(),
        executor=MagicMock(), kill_switch=MagicMock(killed=False),
        broadcaster=None, audit_logger=None, anthropic=None, finnhub=None,
        edgar=None, db=None, regime_history=None, tick_seconds=5.0,
        rth_only=False,
    )
    for r in (
        "executor_blocked:paper_ceiling:position_value:1>2",
        "executor_blocked:paper_ceiling:exposure:3>4",
        "executor_blocked:wide_spread:120bps>100",
        "risk_sizer_rejected",
    ):
        await o._audit_skip(_proposal(), reason=r)
    assert dict(o.skip_counts) == {
        "executor_blocked:paper_ceiling": 2,
        "executor_blocked:wide_spread": 1,
        "risk_sizer_rejected": 1,
    }


@pytest.mark.asyncio
async def test_health_summary_exposes_the_counter():
    from app.api.health import health_summary

    o = SimpleNamespace(skip_counts={"executor_blocked:paper_ceiling": 3})
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(orchestrator=o))
    )
    out = await health_summary(request)  # type: ignore[arg-type]
    assert out["proposal_skips_since_boot"] == {"executor_blocked:paper_ceiling": 3}
