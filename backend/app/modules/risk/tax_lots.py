"""TaxLotTracker — per-symbol lot deque with FIFO/LIFO sell selection.

Each open BUY adds a Lot. SELLs consume lots in either FIFO or LIFO order
and emit Realization records carrying:
  - cost_basis (after wash-sale adjustments if applicable)
  - sale_proceeds
  - holding_period_days
  - long_term (≥ 365 days)
"""
from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

LotMethod = Literal["FIFO", "LIFO"]


@dataclass(slots=True)
class Lot:
    symbol: str
    qty: int
    cost_basis_per_share: float
    acquired_at: datetime
    basis_adjustment: float = 0.0   # applied from wash-sale events


@dataclass(slots=True)
class Realization:
    symbol: str
    qty: int
    cost_basis: float
    sale_proceeds: float
    realized_pnl: float
    holding_period_days: int
    long_term: bool
    sold_at: datetime


class TaxLotTracker:
    def __init__(self, *, method: LotMethod = "FIFO"):
        self.method = method
        self._lots: dict[str, deque[Lot]] = defaultdict(deque)
        self.realizations: list[Realization] = []

    def buy(
        self,
        *,
        symbol: str,
        qty: int,
        price: float,
        ts: datetime,
        basis_adjustment: float = 0.0,
    ) -> None:
        if qty <= 0:
            return
        self._lots[symbol].append(
            Lot(
                symbol=symbol,
                qty=qty,
                cost_basis_per_share=price,
                acquired_at=ts,
                basis_adjustment=basis_adjustment,
            )
        )

    def sell(
        self,
        *,
        symbol: str,
        qty: int,
        price: float,
        ts: datetime,
    ) -> list[Realization]:
        if qty <= 0:
            return []
        out: list[Realization] = []
        remaining = qty
        lots = self._lots[symbol]
        while remaining > 0 and lots:
            lot = lots[0] if self.method == "FIFO" else lots[-1]
            consume = min(remaining, lot.qty)
            cost_basis = (
                lot.cost_basis_per_share * consume + lot.basis_adjustment * consume / max(1, lot.qty)
            )
            sale_proceeds = price * consume
            holding_days = max(0, (ts - lot.acquired_at).days)
            r = Realization(
                symbol=symbol,
                qty=consume,
                cost_basis=cost_basis,
                sale_proceeds=sale_proceeds,
                realized_pnl=sale_proceeds - cost_basis,
                holding_period_days=holding_days,
                long_term=holding_days >= 365,
                sold_at=ts,
            )
            self.realizations.append(r)
            out.append(r)
            lot.qty -= consume
            remaining -= consume
            if lot.qty <= 0:
                if self.method == "FIFO":
                    lots.popleft()
                else:
                    lots.pop()
        return out

    def open_qty(self, symbol: str) -> int:
        return sum(lot.qty for lot in self._lots.get(symbol, ()))

    def open_cost_basis(self, symbol: str) -> float:
        return sum(
            lot.qty * lot.cost_basis_per_share + lot.basis_adjustment
            for lot in self._lots.get(symbol, ())
        )

    def apply_basis_adjustment(self, *, symbol: str, adjustment: float) -> bool:
        """Apply wash-sale basis adjustment to the EARLIEST open lot."""
        lots = self._lots.get(symbol)
        if not lots:
            return False
        target = lots[0] if self.method == "FIFO" else lots[-1]
        target.basis_adjustment += adjustment
        return True
