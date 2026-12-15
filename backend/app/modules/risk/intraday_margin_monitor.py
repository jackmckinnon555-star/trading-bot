"""IntradayMarginMonitor — replaces the eliminated PDT rule.

Per April 2026 SEC change (FINRA SR-2025-017), the legacy PDT 4-trades-in-5-days
rule + $25k minimum was eliminated effective June 4, 2026. It's replaced by
broker-published intraday margin standards.

Key behavior:
  - Computes proposed_exposure_ratio = (sum_of_open_market_value + new_position_value) / equity
  - Blocks new entries when ratio > broker's intraday_max_ratio (default 4.0)
  - Falls back to legacy PDT counter ONLY when:
      (a) feature flag pdt_rule_active=True (still in phase-in window through Oct 20, 2027), AND
      (b) Alpaca's account configuration reports the legacy rule is enforced

Audit trail: every block writes a row to bot_logs at WARN level so
operations can review denied entries.

P.91 (Batch 3) — PDT counting on the LIVE submit path lives in
`PaperExecutor._live_pdt_headroom_block`, NOT here: the operator's real
account is a MARGIN account UNDER $25k, so the FINRA pattern-day-trade
rule (max 3 day trades per 5 rolling business days) DOES apply to it. That
gate TRUSTS THE BROKER's own `daytrade_count` first (per the operator's
decision — the broker sees manual day trades this install cannot) and
falls back to this install's own same-day round trips
(`TradesRepo.count_same_day_round_trips`) only when the broker field is
unavailable. This monitor's `_recent_day_trades` deque is a legacy
in-memory counter that is NOT the source of truth for that gate.

P.100 (P2) — the 4.0 exposure ratio is a BROKER-PARITY BACKSTOP, not an
active control. It mirrors the 4x intraday buying power a margin account
is published at, so the app can never propose an order the broker would
reject on margin. It cannot BIND at the LIVE ceilings: `max_position_pct`
5% x `max_concurrent_positions` 3 caps aggregate exposure at ~15% of
equity by construction — 0.15 vs a 4.00 cap, i.e. ~27x of headroom. The
ratio only becomes reachable if an operator raises the LIVE ceilings to
something extreme, or if the equity read collapses toward zero (which the
`zero_equity` branch already refuses). Treat a `intraday_margin_breach`
row as evidence that a ceiling was mis-set or the account read is wrong,
NOT as routine risk throttling.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import structlog

log = structlog.get_logger("risk.intraday_margin")

PDT_TRADE_WINDOW_DAYS = 5
PDT_MAX_DAY_TRADES = 3   # 3 in 5 days; 4th would trigger
# Broker-parity backstop (see the module docstring): 4x intraday buying
# power. Structurally unreachable at the LIVE ceilings (5% x 3 = ~15% of
# equity), so a breach means a mis-set ceiling or a bad equity read.
DEFAULT_INTRADAY_MAX_RATIO = 4.0


@dataclass(slots=True)
class MarginCheck:
    allowed: bool
    reason: str
    ratio: float
    cap_ratio: float
    legacy_pdt_count: int


class IntradayMarginMonitor:
    """Stateful monitor — feeds proposed exposures and gets allow/deny back."""

    def __init__(
        self,
        *,
        intraday_max_ratio: float = DEFAULT_INTRADAY_MAX_RATIO,
        pdt_rule_active: bool = True,
    ):
        self.intraday_max_ratio = intraday_max_ratio
        self.pdt_rule_active = pdt_rule_active
        self._recent_day_trades: deque[datetime] = deque()

    def record_day_trade(self, *, ts: datetime | None = None) -> None:
        n = ts or datetime.now(UTC)
        self._recent_day_trades.append(n)
        self._purge_old(n)

    def _purge_old(self, now: datetime) -> None:
        cutoff = now - timedelta(days=PDT_TRADE_WINDOW_DAYS)
        while self._recent_day_trades and self._recent_day_trades[0] < cutoff:
            self._recent_day_trades.popleft()

    def day_trade_count(self) -> int:
        self._purge_old(datetime.now(UTC))
        return len(self._recent_day_trades)

    def check(
        self,
        *,
        equity: float,
        sum_open_market_value: float,
        new_position_value: float,
        broker_legacy_pdt_enforced: bool = False,
    ) -> MarginCheck:
        if equity <= 0:
            return MarginCheck(False, "zero_equity", 0.0, self.intraday_max_ratio, self.day_trade_count())

        proposed = sum_open_market_value + max(0.0, new_position_value)
        ratio = proposed / equity

        if ratio > self.intraday_max_ratio:
            return MarginCheck(
                allowed=False,
                reason=f"intraday_margin_breach({ratio:.2f}>{self.intraday_max_ratio:.2f})",
                ratio=ratio,
                cap_ratio=self.intraday_max_ratio,
                legacy_pdt_count=self.day_trade_count(),
            )

        # Legacy PDT — only when both flag active AND broker enforces.
        if self.pdt_rule_active and broker_legacy_pdt_enforced:
            count = self.day_trade_count()
            if count >= PDT_MAX_DAY_TRADES and equity < 25_000.0:
                return MarginCheck(
                    allowed=False,
                    reason=f"legacy_pdt_block({count}_in_{PDT_TRADE_WINDOW_DAYS}d)",
                    ratio=ratio,
                    cap_ratio=self.intraday_max_ratio,
                    legacy_pdt_count=count,
                )

        return MarginCheck(
            allowed=True,
            reason="ok",
            ratio=ratio,
            cap_ratio=self.intraday_max_ratio,
            legacy_pdt_count=self.day_trade_count(),
        )
