"""WashSaleTracker — IRC §1091 wash sale rule.

Per plan §12.2:
  - 30 calendar days before/after a loss disallows it; basis adjusts onto
    the replacement security.
  - Cross-account: taxable + IRA + spouse all trigger wash sale.
  - Substantially-identical: options on the same underlying (Rev. Rul. 2008-5).
  - §475(f) MTM bypass: when `section_475f_elected=True`, all wash sale
    detection is skipped (eliminated by the election).

Tracker semantics:
  - On every CLOSED trade, if pnl < 0, register the loss.
  - On every BUY (any account, including option on same underlying),
    flag if any registered loss occurred within ±30 calendar days.
  - Flagged buys produce a `WashSaleEvent` with the disallowed amount and
    the basis adjustment to apply to the replacement.

This module is INFORMATIONAL — it doesn't block trades; the tax-lot tracker
applies the basis adjustment. The compliance dashboard surfaces the
quarterly wash sale roll-up.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

WASH_WINDOW_DAYS = 30
AccountKind = Literal["TAXABLE", "IRA", "SPOUSE"]


@dataclass(slots=True)
class LossRecord:
    symbol: str
    underlying: str          # for option positions, the stock underlying
    amount: float            # positive number — the disallowed potential
    closed_at: datetime
    account: AccountKind


@dataclass(slots=True)
class WashSaleEvent:
    symbol: str
    underlying: str
    purchased_at: datetime
    matched_loss: LossRecord
    disallowed_loss: float
    basis_adjustment: float


def is_substantially_identical(a_underlying: str, b_underlying: str) -> bool:
    return a_underlying.upper() == b_underlying.upper()


class WashSaleTracker:
    def __init__(self, *, section_475f_elected: bool = False):
        self.section_475f_elected = section_475f_elected
        # underlying → list of LossRecord
        self._losses: dict[str, list[LossRecord]] = defaultdict(list)

    def register_close(
        self,
        *,
        symbol: str,
        underlying: str,
        pnl: float,
        closed_at: datetime,
        account: AccountKind = "TAXABLE",
    ) -> None:
        if self.section_475f_elected:
            return
        if pnl >= 0:
            return
        rec = LossRecord(
            symbol=symbol,
            underlying=underlying.upper(),
            amount=abs(pnl),
            closed_at=closed_at,
            account=account,
        )
        self._losses[rec.underlying].append(rec)

    def check_purchase(
        self,
        *,
        symbol: str,
        underlying: str,
        purchased_at: datetime,
        account: AccountKind = "TAXABLE",
    ) -> list[WashSaleEvent]:
        if self.section_475f_elected:
            return []
        out: list[WashSaleEvent] = []
        underlying = underlying.upper()
        window = timedelta(days=WASH_WINDOW_DAYS)
        for loss in self._losses.get(underlying, []):
            if abs(purchased_at - loss.closed_at) > window:
                continue
            # Cross-account triggers regardless of account match.
            out.append(
                WashSaleEvent(
                    symbol=symbol,
                    underlying=underlying,
                    purchased_at=purchased_at,
                    matched_loss=loss,
                    disallowed_loss=loss.amount,
                    basis_adjustment=loss.amount,
                )
            )
        # Discard any account_kind to suppress "unused" lint
        _ = account
        return out

    def quarterly_summary(
        self, *, period_start: datetime, period_end: datetime
    ) -> dict[str, float]:
        out: dict[str, float] = defaultdict(float)
        for underlying, losses in self._losses.items():
            for r in losses:
                if period_start <= r.closed_at <= period_end:
                    out[underlying] += r.amount
        return dict(out)

    def all_losses(self) -> Iterable[LossRecord]:
        for losses in self._losses.values():
            yield from losses
