"""P.95 — a LIVE `PaperExecutor` wired the way PRODUCTION wires it.

Why this file exists.

The P.95 audit found that the LIVE submit path deadlocked on its own
non-reentrant lock the first time an order cleared the gates — and that
2589 passing tests never noticed, because **no test assembled the four-way
combination production actually has**:

    mode="LIVE"  +  live_lock  +  a live-venue broker  +  engine_state_repo

Each existing LIVE test had three of the four:
  * `test_paper_live_ceilings._executor()`  — no `engine_state_repo`
  * `test_live_submit_gate`                 — no `engine_state_repo`
  * `test_p91_batch7_review_fixes`          — has the repo, but calls
    `_ensure_live_day()` directly, never through a held lock

`engine_state_repo` was the missing ingredient every time, and it is
exactly the one that arms the bug: `_ensure_live_day` early-returns when
the repo is None (`paper.py:755`), so a test without it can never reach
the second `acquire()`.

So this harness assembles all four, and every LIVE `submit()` in the suite
goes through `live_submit()`, which wraps the call in `asyncio.wait_for`.
A regression is then a RED TEST, not a hung CI job.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from app.modules.executor.paper import PaperExecutor

from tests.unit._live_lock_fakes import OpenLiveLock

# Generous enough that a slow machine never flakes, short enough that a
# real deadlock fails the test in seconds instead of hanging the run.
LIVE_SUBMIT_TIMEOUT_S = 5.0

# P.100 review C23 — a LIVE entry now needs a FRESH quote that prices the
# order inside the slippage the risk gate assumed (a market fallback is
# refused). Production LIVE always has one; so does the harness by default:
# `live_submit` supplies a tight two-sided quote at the plan's entry unless a
# test passed its own `quote=` (including an explicit None, to test refusal).
AUTO_QUOTE = object()


def fresh_quote(symbol: str, entry: float):
    from datetime import UTC, datetime

    from app.modules.market_data.models import Quote

    e = float(entry)
    return Quote(symbol=symbol, ts=datetime.now(UTC), bid=round(e * 0.9999, 4), ask=e)


class FakeEngineState:
    """Stand-in for `EngineStateRepo` — the ingredient production has and
    every prior LIVE submit test omitted."""

    def __init__(self, data: dict | None = None):
        self.data = dict(data or {})
        self.sets: list[tuple[str, object]] = []

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value):
        self.data[key] = value
        self.sets.append((key, value))


def live_plan(
    *,
    symbol: str = "AAPL",
    side: str = "BUY",
    qty: int = 100,
    entry: float = 10.0,
    stop: float = 9.5,
    target: float | None = None,
    max_hold: int = 3600,
    price_tier: str = "MID",
):
    return SimpleNamespace(
        symbol=symbol,
        side=side,
        qty=qty,
        entry_price=entry,
        stop_price=stop,
        target_price=target if target is not None else entry * 1.1,
        stop_limit_price=stop * 0.99,
        price_tier=price_tier,
        atr_stop_mult=1.5,
        atr_target_mult=3.0,
        max_hold_seconds=max_hold,
    )


def live_account(equity: float = 100_000.0, **kw):
    base = dict(
        equity=equity,
        trading_blocked=False,
        account_blocked=False,
        pattern_day_trader=False,
        daytrade_count=None,
        status="ACTIVE",
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _order(order_id: str = "ord-1"):
    """A mapped OrderRef shaped like `AlpacaClient._map_order` returns."""
    return SimpleNamespace(id=order_id, legs=[], status="accepted")


def live_executor(
    *,
    engine_state_repo=None,
    live_ceilings=None,
    live_lock=None,
    audit_logger=None,
    broadcaster=None,
    equity: float = 100_000.0,
    own_open: list | None = None,
    positions: list | None = None,
    account=None,
    quote=AUTO_QUOTE,
    submit_bracket=None,
    trade_id: int = 1,
    mode: str = "LIVE",
) -> PaperExecutor:
    """A `PaperExecutor` wired exactly as production wires it in LIVE.

    Defaults let a submit run END TO END (broker accepts, row persists) so
    a test can assert `submit()` RETURNS — which is the whole point.
    """
    alpaca = MagicMock()
    alpaca.venue = "live" if mode == "LIVE" else "paper"
    alpaca.get_account = AsyncMock(
        return_value=account if account is not None else live_account(equity)
    )
    alpaca.list_positions = AsyncMock(return_value=positions or [])
    alpaca.submit_bracket = (
        submit_bracket
        if submit_bracket is not None
        else AsyncMock(return_value=_order())
    )
    # `_entry_order_type` fetches a quote for the marketable-limit entry;
    # None makes it fall back to a market order without a network call.
    alpaca._harness_auto_quote = quote is AUTO_QUOTE
    alpaca.get_quote = AsyncMock(return_value=None if quote is AUTO_QUOTE else quote)

    trades = MagicMock()
    trades.list_open = AsyncMock(return_value=list(own_open or []))
    trades.count_same_day_round_trips = AsyncMock(return_value=0)
    trades.insert = AsyncMock(return_value=trade_id)

    return PaperExecutor(
        alpaca=alpaca,
        trades=trades,
        slippage=MagicMock(),
        broadcaster=broadcaster,
        mode=mode,
        live_lock=live_lock if live_lock is not None else OpenLiveLock(),
        live_ceilings=live_ceilings,
        audit_logger=audit_logger,
        engine_state_repo=(
            engine_state_repo
            if engine_state_repo is not None
            else FakeEngineState()
        ),
    )


async def live_submit(ex: PaperExecutor, plan=None, *, timeout: float | None = None,
                      signal_score: float = 1.0, signal_tags=("strat:TEST",),
                      regime: str | None = None):
    """Every LIVE submit in the suite goes through here.

    The `wait_for` is not defensive padding — it is the assertion. Without
    it a re-introduced deadlock hangs the whole test run instead of failing
    one test.
    """
    plan = plan if plan is not None else live_plan()
    if getattr(ex.alpaca, "_harness_auto_quote", False):
        ex.alpaca.get_quote = AsyncMock(
            return_value=fresh_quote(plan.symbol, plan.entry_price)
        )
    return await asyncio.wait_for(
        ex.submit(
            plan,
            signal_score=signal_score,
            signal_tags=list(signal_tags),
            regime=regime,
        ),
        timeout=timeout if timeout is not None else LIVE_SUBMIT_TIMEOUT_S,
    )
