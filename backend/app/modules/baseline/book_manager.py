"""BookManager — opens / closes baseline books for registered strategies.

Called on lifespan boot and from `POST /api/baseline/reset`.
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import structlog

from app.db.repos.baseline_book_repo import BaselineBookRepo
from app.db.repos.baseline_trade_repo import BaselineTradeRepo
from app.modules.market_data.baseline_broker import BaselineBroker

log = structlog.get_logger("baseline.book_manager")


class BookManager:
    def __init__(
        self,
        *,
        book_repo: BaselineBookRepo,
        trade_repo: BaselineTradeRepo,
        broker: BaselineBroker,
        starting_equity_per_strategy: float,
        tenant_id: str = "default",
    ) -> None:
        self.book_repo = book_repo
        self.trade_repo = trade_repo
        self.broker = broker
        self.starting_equity = float(starting_equity_per_strategy)
        self.tenant_id = tenant_id
        self.book_ids: dict[str, int] = {}  # strategy_id → book_id

    async def ensure_open_for(self, strategy_ids: Iterable[str]) -> None:
        """Idempotent. Open a book for each strategy that doesn't have
        an open one yet, and register the book with the broker so its
        order book is namespaced correctly.
        """
        for sid in strategy_ids:
            book_id = await self.book_repo.open_book(
                strategy_id=sid,
                starting_equity=self.starting_equity,
                tenant_id=self.tenant_id,
            )
            self.book_ids[sid] = book_id
            self.broker.register_book(book_id=book_id, strategy_id=sid)

    async def reset(self, strategy_ids: Iterable[str]) -> dict[str, Any]:
        """Close every open book + orphan any OPEN trades, then reopen
        fresh books at the configured starting equity."""
        n_closed = await self.book_repo.close_all_open(tenant_id=self.tenant_id)
        n_orphaned = await self.trade_repo.mark_orphaned_open_as_canceled(
            tenant_id=self.tenant_id,
        )
        self.book_ids.clear()
        await self.ensure_open_for(strategy_ids)
        log.info(
            "baseline.book_manager.reset",
            n_closed=n_closed,
            n_orphaned=n_orphaned,
            n_reopened=len(self.book_ids),
        )
        return {
            "closed": n_closed,
            "orphaned_open_trades": n_orphaned,
            "reopened": len(self.book_ids),
            "book_ids": dict(self.book_ids),
        }

    def book_id_for(self, strategy_id: str) -> int | None:
        return self.book_ids.get(strategy_id)
