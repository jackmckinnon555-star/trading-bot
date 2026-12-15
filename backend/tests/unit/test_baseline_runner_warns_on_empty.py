"""P.41.K — BaselineRunner surfaces an empty strategies list.

Regression context: in DEMO with no Alpaca creds, every cited strategy
declares `requires=["alpaca"]` and the primary orchestrator's
`register()` skips them. If MOMENTUM_DEMO is ALSO excluded from
baseline (the bug we just fixed at `lifespan.py:1127-1131`), the
BaselineRunner ends up constructed with `strategies=[]`. The tick
loop runs forever but iterates nothing — operators report "the bot
isn't trading" with no actionable signal anywhere.

The defensive guard: WARN log + one-shot audit row tagged
`BASELINE_NO_STRATEGIES_REGISTERED`. Fires exactly once per runner
lifetime (not on every 5s tick).
"""
from __future__ import annotations

from typing import Any

import pytest

from app.db.repos.baseline_book_repo import BaselineBookRepo
from app.db.repos.baseline_trade_repo import BaselineTradeRepo
from app.modules.baseline.book_manager import BookManager
from app.modules.baseline.runner import BaselineRunner
from app.modules.market_data.baseline_broker import BaselineBroker


class _RecordingAuditLogger:
    """Minimal audit-logger stand-in: captures `record()` calls in a list."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def record(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)


def _build_runner(db, *, strategies, audit_logger=None) -> BaselineRunner:
    book_repo = BaselineBookRepo(db)
    trade_repo = BaselineTradeRepo(db)
    broker = BaselineBroker(slippage_bps=0.0)
    book_manager = BookManager(
        book_repo=book_repo,
        trade_repo=trade_repo,
        broker=broker,
        starting_equity_per_strategy=10_000.0,
    )
    return BaselineRunner(
        broker=broker,
        book_manager=book_manager,
        book_repo=book_repo,
        trade_repo=trade_repo,
        strategies=strategies,
        audit_logger=audit_logger,
        tenant_id="default",
    )


@pytest.mark.asyncio
async def test_warmup_warns_when_strategies_empty(db, monkeypatch):
    """warmup() must log + audit when constructed with strategies=[].

    We monkeypatch the runner module's `log.warning` to capture calls
    directly — structlog's transport configuration varies by test
    environment (caplog vs capsys vs file), so spying on the call
    site itself is the most reliable assertion.
    """
    audit = _RecordingAuditLogger()
    runner = _build_runner(db, strategies=[], audit_logger=audit)

    from app.modules.baseline import runner as runner_mod

    warn_calls: list[tuple[str, dict[str, Any]]] = []

    def _spy_warning(event: str, **kw: Any) -> None:
        warn_calls.append((event, kw))

    monkeypatch.setattr(runner_mod.log, "warning", _spy_warning)

    await runner.warmup()

    # WARN call captured directly at the log.warning call site
    empty_warns = [
        c for c in warn_calls
        if c[0] == "baseline.no_strategies_registered"
    ]
    assert len(empty_warns) >= 1, (
        f"Expected baseline.no_strategies_registered WARN. "
        f"Got calls: {warn_calls}"
    )

    # Exactly one audit row recorded
    no_strat_rows = [
        c for c in audit.calls
        if c.get("action") == "BASELINE_NO_STRATEGIES_REGISTERED"
    ]
    assert len(no_strat_rows) == 1


@pytest.mark.asyncio
async def test_repeated_ticks_emit_warning_exactly_once(db):
    """Five ticks against an empty runner emit exactly one audit row."""
    audit = _RecordingAuditLogger()
    runner = _build_runner(db, strategies=[], audit_logger=audit)
    # Skip warmup to verify the tick() backstop also dedupes
    for _ in range(5):
        await runner.tick()
    no_strat_rows = [
        c for c in audit.calls
        if c.get("action") == "BASELINE_NO_STRATEGIES_REGISTERED"
    ]
    assert len(no_strat_rows) == 1, (
        f"Expected exactly one audit row across 5 ticks; "
        f"got {len(no_strat_rows)}: {no_strat_rows}"
    )


@pytest.mark.asyncio
async def test_nonempty_strategies_do_not_warn(db):
    """A runner with at least one strategy never emits the empty-warning."""
    audit = _RecordingAuditLogger()

    class _NoopStrategy:
        id = "NOOP_TEST"

        async def warmup(self, ctx):  # type: ignore[no-untyped-def]
            return None

        async def emit_proposals(self, ctx):  # type: ignore[no-untyped-def]
            if False:
                yield  # pragma: no cover

    runner = _build_runner(
        db, strategies=[_NoopStrategy()], audit_logger=audit,
    )
    await runner.warmup()
    for _ in range(3):
        await runner.tick()
    no_strat_rows = [
        c for c in audit.calls
        if c.get("action") == "BASELINE_NO_STRATEGIES_REGISTERED"
    ]
    assert no_strat_rows == []
