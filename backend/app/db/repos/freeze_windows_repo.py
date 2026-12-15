"""Freeze windows repository (P.28.C4).

Operator-declared date-range freezes. While a freeze is active for a
(strategy, param) scope, Tier-2 / Tier-4 must skip auto-applying tunes.

Schema in `0014_freeze_windows.py`:
    - strategy_id (nullable: NULL = global)
    - param (nullable: NULL = whole strategy)
    - from_iso, until_iso (UTC ISO strings)
    - reason, by, created_at
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select

from app.db.models import FreezeWindowModel


@dataclass(slots=True, frozen=True)
class FreezeRow:
    id: int
    strategy_id: str | None
    param: str | None
    from_iso: str
    until_iso: str
    reason: str | None
    by: str
    created_at: datetime | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "strategy_id": self.strategy_id,
            "param": self.param,
            "from_iso": self.from_iso,
            "until_iso": self.until_iso,
            "reason": self.reason,
            "by": self.by,
            "created_at": (
                self.created_at.isoformat() if self.created_at else None
            ),
        }


def _to_row(model: FreezeWindowModel) -> FreezeRow:
    return FreezeRow(
        id=int(model.id),
        strategy_id=model.strategy_id,
        param=model.param,
        from_iso=model.from_iso,
        until_iso=model.until_iso,
        reason=model.reason,
        by=model.by,
        created_at=model.created_at,
    )


class FreezeWindowsRepo:
    def __init__(self, db) -> None:
        self.db = db

    async def add(
        self,
        *,
        strategy_id: str | None,
        param: str | None,
        from_iso: str,
        until_iso: str,
        reason: str | None = None,
        by: str = "operator",
    ) -> int:
        async with self.db.session() as s:
            row = FreezeWindowModel(
                strategy_id=strategy_id,
                param=param,
                from_iso=from_iso,
                until_iso=until_iso,
                reason=reason,
                by=by,
            )
            s.add(row)
            await s.commit()
            await s.refresh(row)
            return int(row.id)

    async def delete(self, freeze_id: int) -> bool:
        async with self.db.session() as s:
            r = await s.execute(
                delete(FreezeWindowModel).where(FreezeWindowModel.id == freeze_id)
            )
            await s.commit()
            return (r.rowcount or 0) > 0

    async def list_all(self) -> list[FreezeRow]:
        async with self.db.session() as s:
            r = await s.execute(
                select(FreezeWindowModel).order_by(FreezeWindowModel.id.desc())
            )
            return [_to_row(m) for m in r.scalars().all()]

    async def list_active(
        self, *, now: datetime | None = None
    ) -> list[FreezeRow]:
        if now is None:
            now = datetime.now(UTC)
        now_iso = now.isoformat()
        async with self.db.session() as s:
            r = await s.execute(
                select(FreezeWindowModel)
                .where(FreezeWindowModel.from_iso <= now_iso)
                .where(FreezeWindowModel.until_iso >= now_iso)
                .order_by(FreezeWindowModel.id.desc())
            )
            return [_to_row(m) for m in r.scalars().all()]


def is_frozen(
    freezes: list[FreezeRow],
    *,
    strategy_id: str,
    param: str,
    now: datetime | None = None,
) -> tuple[bool, str | None]:
    """Check whether a (strategy, param) is frozen at `now`.

    A freeze with NULL strategy_id matches anything (global freeze).
    A freeze with strategy_id but NULL param matches all params on
    that strategy. A freeze with both fields matches only that pair.

    Returns (is_frozen, reason) — `reason` is the matching freeze's
    reason field for audit visibility.
    """
    if now is None:
        now = datetime.now(UTC)
    now_iso = now.isoformat()
    for f in freezes:
        # Time window check (defensive — list_active should have
        # already filtered, but in_frozen may receive list_all).
        if not (f.from_iso <= now_iso <= f.until_iso):
            continue
        # Strategy match
        if f.strategy_id is not None and f.strategy_id != strategy_id:
            continue
        # Param match
        if f.param is not None and f.param != param:
            continue
        # Match
        return True, (f.reason or f"freeze_id={f.id}")
    return False, None
