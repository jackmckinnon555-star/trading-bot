"""Daily report — runs at 16:05 ET, synthesizes a 3-paragraph narrative
via Anthropic Haiku 4.5 with 5-min ephemeral prompt caching.

Per plan §2.3:
  - 1× per day at 16:05 ET.
  - 500-token system prompt → cached at 1.25× write cost; subsequent
    refresh hits cost 0.10× base.
  - 2K input + 600 output → first call ~$0.0056, subsequent ~$0.0006.
  - 30 reports/mo → ~$0.17/mo.

Falls back to a numeric-only digest if the Anthropic API is unavailable.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from datetime import time as dtime
from zoneinfo import ZoneInfo

import structlog

from app.db.models import TradeModel
from app.modules.market_data.anthropic_client import AnthropicClient

log = structlog.get_logger("notifier.daily_report")
ET = ZoneInfo("America/New_York")
SCHEDULE_TIME_ET = dtime(16, 5)

SYSTEM_PROMPT = (
    "You are a disciplined day-trading desk analyst. Given a JSON summary of "
    "a single trading day, write a CONCISE 3-paragraph desk note in plain "
    "professional English. Paragraph 1: headline P&L + win-rate + key tail "
    "events. Paragraph 2: what worked (top signals, regime fit, slippage). "
    "Paragraph 3: what didn't work + one concrete improvement to consider for "
    "tomorrow. Avoid hype. No 'guaranteed', no projections. Reference numbers "
    "from the JSON literally; do not invent. Keep it under 250 words total."
    + "\n\n# Format\nReturn plain markdown — no headings, no lists. Each paragraph"
    " separated by a blank line.\n"
    + "\n" * 30  # padding to hit cache breakpoint min token count
)


@dataclass(slots=True)
class DailyDigest:
    date: date
    trades: int
    wins: int
    losses: int
    win_rate: float
    total_pnl: float
    avg_win: float
    avg_loss: float
    profit_factor: float
    avg_slippage: float
    top_tags: list[tuple[str, int]]
    worst_loss: float
    best_win: float
    reason_breakdown: dict[str, int]


def compute_digest(trades: Iterable[TradeModel], *, day: date) -> DailyDigest:
    pnls: list[float] = []
    slippages: list[float] = []
    tag_count: dict[str, int] = {}
    reasons: dict[str, int] = {}

    for t in trades:
        if t.status != "CLOSED" or t.pnl is None:
            continue
        pnls.append(t.pnl)
        if t.slippage_bps is not None:
            slippages.append(abs(t.slippage_bps))
        for tag in (t.signal_tags or []):
            tag_count[tag] = tag_count.get(tag, 0) + 1
        if t.reason:
            reasons[t.reason] = reasons.get(t.reason, 0) + 1

    n = len(pnls)
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    sum_wins = sum(wins) if wins else 0.0
    sum_losses_abs = abs(sum(losses)) if losses else 0.0
    pf = (sum_wins / sum_losses_abs) if sum_losses_abs > 0 else (float("inf") if sum_wins > 0 else 0.0)

    return DailyDigest(
        date=day,
        trades=n,
        wins=len(wins),
        losses=len(losses),
        win_rate=(len(wins) / n) if n > 0 else 0.0,
        total_pnl=sum(pnls),
        avg_win=(sum_wins / len(wins)) if wins else 0.0,
        avg_loss=(sum(losses) / len(losses)) if losses else 0.0,
        profit_factor=(2.0 if pf == float("inf") else pf),
        avg_slippage=(sum(slippages) / len(slippages)) if slippages else 0.0,
        top_tags=sorted(tag_count.items(), key=lambda kv: kv[1], reverse=True)[:5],
        worst_loss=min(pnls) if pnls else 0.0,
        best_win=max(pnls) if pnls else 0.0,
        reason_breakdown=reasons,
    )


def numeric_fallback(digest: DailyDigest) -> str:
    return (
        f"Day {digest.date.isoformat()}: {digest.trades} trades, "
        f"{digest.win_rate:.1%} win rate, P&L ${digest.total_pnl:,.2f}, "
        f"PF {digest.profit_factor:.2f}, avg slip {digest.avg_slippage:.1f} bps. "
        f"Best win ${digest.best_win:,.2f}, worst loss ${digest.worst_loss:,.2f}. "
        f"Reasons: {dict(sorted(digest.reason_breakdown.items()))}."
    )


class DailyReportBuilder:
    def __init__(
        self,
        *,
        anthropic: AnthropicClient,
        reports_repo=None,
        broadcaster=None,
        budget_check=None,
    ):
        self.anthropic = anthropic
        self.reports_repo = reports_repo
        self.broadcaster = broadcaster
        # P.101 — optional async () -> bool; False skips the AI narrative
        # (the numeric fallback is used). Wired by callers that can read the
        # governor's spend record.
        self.budget_check = budget_check

    async def build(self, *, trades: list[TradeModel], day: date) -> dict:
        digest = compute_digest(trades, day=day)

        narrative: str | None = None
        allowed = True
        if self.anthropic.available and self.budget_check is not None:
            try:
                allowed = bool(await self.budget_check())
            except Exception as e:  # noqa: BLE001 — fail closed on the narrative only
                log.warning("daily_report.budget_check_err", err=str(e))
                allowed = False
        if self.anthropic.available and allowed:
            user_prompt = (
                "JSON summary:\n"
                f"date={digest.date.isoformat()}\n"
                f"trades={digest.trades}\n"
                f"win_rate={digest.win_rate:.4f}\n"
                f"total_pnl={digest.total_pnl:.2f}\n"
                f"avg_win={digest.avg_win:.2f}\n"
                f"avg_loss={digest.avg_loss:.2f}\n"
                f"profit_factor={digest.profit_factor:.2f}\n"
                f"avg_slippage_bps={digest.avg_slippage:.2f}\n"
                f"best_win={digest.best_win:.2f}\n"
                f"worst_loss={digest.worst_loss:.2f}\n"
                f"top_tags={digest.top_tags}\n"
                f"reason_breakdown={dict(sorted(digest.reason_breakdown.items()))}"
            )
            try:
                narrative = await self.anthropic.synthesize(
                    system_prompt=SYSTEM_PROMPT,
                    user_prompt=user_prompt,
                    max_tokens=600,
                    temperature=0.3,
                    use_cache=True,
                    feature="daily_report",
                )
            except Exception as e:
                log.warning("daily_report.anthropic_err", err=str(e))

        if not narrative:
            narrative = numeric_fallback(digest)

        if self.reports_repo is not None:
            try:
                await self.reports_repo.upsert(
                    date=digest.date,
                    trades=digest.trades,
                    wins=digest.wins,
                    losses=digest.losses,
                    win_rate=digest.win_rate,
                    total_pnl=digest.total_pnl,
                    avg_win=digest.avg_win,
                    avg_loss=digest.avg_loss,
                    profit_factor=digest.profit_factor,
                    avg_slippage=digest.avg_slippage,
                    narrative_md=narrative,
                )
            except Exception as e:
                log.warning("daily_report.persist_err", err=str(e))

        if self.broadcaster is not None:
            self.broadcaster.publish(
                "LOGS",
                {
                    "ts": datetime.now(UTC).isoformat(),
                    "level": "NOTIFY",
                    "module": "notifier.daily_report",
                    "message": f"Daily report ({digest.date.isoformat()}) — "
                    f"{digest.trades} trades, P&L ${digest.total_pnl:,.2f}",
                },
            )
        return {
            "date": digest.date.isoformat(),
            "trades": digest.trades,
            "narrative_md": narrative,
            "total_pnl": digest.total_pnl,
        }


def next_run_at(now_utc: datetime | None = None) -> datetime:
    """Return the next 16:05 ET as a UTC datetime, skipping weekends."""
    n = (now_utc or datetime.now(UTC)).astimezone(ET)
    target = n.replace(
        hour=SCHEDULE_TIME_ET.hour,
        minute=SCHEDULE_TIME_ET.minute,
        second=0,
        microsecond=0,
    )
    if target <= n:
        target = target + timedelta(days=1)
    while target.weekday() >= 5:
        target = target + timedelta(days=1)
    return target.astimezone(UTC)
