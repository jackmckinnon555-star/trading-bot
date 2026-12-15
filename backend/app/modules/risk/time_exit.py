"""Time-based exits: max-hold + 15:55 ET force-close.

Per LinkedIn-post architecture insight: 68.9% of failed trades exit on
max_hold time, not on stop or target. The optimizer's hold_mult is the
primary lever to address this; this module enforces the policy.

Two mechanisms:
  1. MaxHoldExit       — per-trade timeout based on entry_time + max_hold_seconds
  2. ForceCloseAt1555  — APScheduler cron at 15:55 ET that flushes ALL open
                          positions before the closing auction.
"""
from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from datetime import time as dtime
from zoneinfo import ZoneInfo

import structlog

from app.db.models import TradeModel

log = structlog.get_logger("risk.time_exit")
ET = ZoneInfo("America/New_York")
FORCE_CLOSE_AT = dtime(15, 55)


def is_max_hold_exceeded(trade: TradeModel, *, now: datetime | None = None) -> bool:
    if trade.status != "OPEN":
        return False
    if trade.max_hold_seconds is None:
        return False
    n = now or datetime.now(UTC)
    deadline = trade.entry_time + timedelta(seconds=trade.max_hold_seconds)
    return n >= deadline


def is_force_close_window(*, now: datetime | None = None) -> bool:
    n = (now or datetime.now(UTC)).astimezone(ET)
    if n.weekday() >= 5:
        return False
    return n.time() >= FORCE_CLOSE_AT


def select_trades_to_force_exit(
    open_trades: Iterable[TradeModel], *, now: datetime | None = None
) -> list[tuple[int, str]]:
    """Returns list of (trade_id, reason) for trades that should be exited."""
    out: list[tuple[int, str]] = []
    n = now or datetime.now(UTC)
    force_close = is_force_close_window(now=n)
    for t in open_trades:
        if force_close:
            out.append((t.id, "TIME_FORCED_EOD"))
            continue
        if is_max_hold_exceeded(t, now=n):
            out.append((t.id, "TIME_MAX_HOLD"))
    return out
