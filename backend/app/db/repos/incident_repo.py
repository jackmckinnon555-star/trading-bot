"""P.92 Part B — IncidentRepo: the app's memory of its own failures.

One row per FINGERPRINT (action + stable payload keys). An occurrence of a
known fingerprint increments `count` and moves `last_seen`; recurrence
after RESOLVED reopens the row with the count still accumulating — the
honest reading of "it happened again". Ingestion is best-effort from the
audit alert-hook chain; a storage failure here must never break the audit
write or mute an alert (the caller guarantees that, this repo just never
does anything surprising).

Times follow the codebase convention: naive UTC in the DB.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import select, update

from app.db.models import IncidentModel
from app.db.session import Database

log = structlog.get_logger("repo.incidents")

# Payload keys that may participate in a fingerprint — stable identifiers
# only, never values/timestamps (a fingerprint must survive recurrence).
_FINGERPRINT_KEYS = ("strategy_id", "symbol", "key")

# Recovery actions that auto-resolve their paired incident fingerprint.
RECOVERY_PAIRS: dict[str, str] = {
    "LIVE_BROKER_READ_RECOVERED": "LIVE_BROKER_READ_STALLED",
    "DATA_FEED_RECOVERED": "DATA_FEED_DEGRADED",
    # P.95 — the new operational signals, so their incidents close
    # themselves instead of sitting OPEN in the ledger forever.
    "STRATEGY_TICK_RECOVERED": "STRATEGY_TICK_STALLED",
    "LOCAL_BACKUP_WRITTEN": "LOCAL_BACKUP_FAILED",
    # P.101 review 19 — the reconciler's degraded episode closes too.
    "RECONCILER_RECOVERED": "RECONCILER_DEGRADED",
    # P.101 review 19 — a safety loop's heartbeat came back (per loop: the
    # payload's `key` narrows the resolve to that loop's incident).
    "LOOP_HEARTBEAT_RECOVERED": "LOOP_HEARTBEAT_DEAD",
}


def fingerprint_for(action: str, payload: dict | None) -> str:
    parts = [str(action or "").upper()]
    p = payload or {}
    for k in _FINGERPRINT_KEYS:
        v = p.get(k)
        if v:
            parts.append(f"{k}={v}")
    return ":".join(parts)


class IncidentRepo:
    def __init__(self, db: Database, tenant_id: str = "default"):
        self.db = db
        self.tenant_id = tenant_id

    async def upsert_occurrence(
        self,
        *,
        action: str,
        payload: dict | None = None,
        severity: str = "CRITICAL",
        ts: datetime | None = None,
    ) -> str:
        """Record one occurrence; returns the fingerprint."""
        now = (ts or datetime.now(UTC)).replace(tzinfo=None)
        fp = fingerprint_for(action, payload)
        # P.92 diff review — two concurrent FIRST occurrences of the same
        # fingerprint can both take the insert branch; the loser hits the
        # unique constraint. One retry lands on the increment branch.
        for attempt in (1, 2):
            try:
                await self._upsert_once(fp, action, payload, severity, now)
                return fp
            except Exception as e:  # noqa: BLE001
                if attempt == 2:
                    raise
                log.debug("incidents.upsert_retry", err=str(e))
        return fp

    async def _upsert_once(
        self, fp: str, action: str, payload: dict | None,
        severity: str, now: datetime,
    ) -> None:
        async with self.db.session() as s:
            r = await s.execute(
                select(IncidentModel).where(
                    IncidentModel.tenant_id == self.tenant_id,
                    IncidentModel.fingerprint == fp,
                )
            )
            row = r.scalar_one_or_none()
            if row is None:
                s.add(
                    IncidentModel(
                        tenant_id=self.tenant_id,
                        fingerprint=fp,
                        action=str(action).upper(),
                        severity=severity,
                        first_seen=now,
                        last_seen=now,
                        count=1,
                        status="OPEN",
                        last_payload_json=dict(payload or {}),
                    )
                )
            else:
                row.count = int(row.count or 0) + 1
                row.last_seen = now
                row.last_payload_json = dict(payload or {})
                if row.status == "RESOLVED":
                    # It happened again — the resolution did not hold.
                    row.status = "OPEN"
                    row.resolution_note = (
                        f"REOPENED {now.isoformat()} — recurred after: "
                        f"{row.resolution_note or '(no note)'}"
                    )
                    row.resolved_at = None
                    row.resolved_by = None
            await s.commit()

    async def auto_resolve(
        self,
        *,
        recovery_action: str,
        note: str | None = None,
        payload: dict | None = None,
    ) -> bool:
        """Resolve the incident paired with a recovery action (all
        fingerprints sharing the paired action prefix — a recovery clears
        the condition, whichever strategy/symbol variants it produced).

        P.101 review 19 — when the recovery payload carries a stable
        fingerprint key (strategy_id / symbol / key), only the incident with
        the SAME key is resolved: one loop's recovery must not close
        another loop's open incident."""
        paired = RECOVERY_PAIRS.get(str(recovery_action).upper())
        if paired is None:
            return False
        now = datetime.now(UTC).replace(tzinfo=None)
        conds = [
            IncidentModel.tenant_id == self.tenant_id,
            IncidentModel.action == paired,
            IncidentModel.status == "OPEN",
        ]
        if any((payload or {}).get(k) for k in _FINGERPRINT_KEYS):
            conds.append(
                IncidentModel.fingerprint == fingerprint_for(paired, payload)
            )
        async with self.db.session() as s:
            await s.execute(
                update(IncidentModel)
                .where(*conds)
                .values(
                    status="RESOLVED",
                    resolved_at=now,
                    resolved_by="auto",
                    resolution_note=(
                        note or f"auto-resolved by {recovery_action}"
                    ),
                )
            )
            await s.commit()
        return True

    async def open_by_action(self, action: str) -> list[IncidentModel]:
        """P.99 INC-5 — every OPEN incident recorded for ``action``."""
        async with self.db.session() as s:
            r = await s.execute(
                select(IncidentModel).where(
                    IncidentModel.tenant_id == self.tenant_id,
                    IncidentModel.action == str(action).upper(),
                    IncidentModel.status == "OPEN",
                )
            )
            return list(r.scalars().all())

    async def auto_resolve_id(self, incident_id: int, *, note: str) -> bool:
        """P.99 INC-5 — resolve ONE open incident whose condition cleared.
        False when it is missing or no longer OPEN (never re-resolves)."""
        now = datetime.now(UTC).replace(tzinfo=None)
        async with self.db.session() as s:
            r = await s.execute(
                select(IncidentModel).where(
                    IncidentModel.tenant_id == self.tenant_id,
                    IncidentModel.id == int(incident_id),
                    IncidentModel.status == "OPEN",
                )
            )
            row = r.scalar_one_or_none()
            if row is None:
                return False
            row.status = "RESOLVED"
            row.resolution_note = note
            row.resolved_at = now
            row.resolved_by = "auto"
            await s.commit()
        return True

    async def resolve(
        self, incident_id: int, *, note: str, by: str = "operator"
    ) -> bool:
        now = datetime.now(UTC).replace(tzinfo=None)
        async with self.db.session() as s:
            r = await s.execute(
                select(IncidentModel).where(
                    IncidentModel.tenant_id == self.tenant_id,
                    IncidentModel.id == int(incident_id),
                )
            )
            row = r.scalar_one_or_none()
            if row is None:
                return False
            row.status = "RESOLVED"
            row.resolution_note = note
            row.resolved_at = now
            row.resolved_by = by
            await s.commit()
        return True

    async def list_recent(
        self, *, status: str | None = None, limit: int = 100
    ) -> list[IncidentModel]:
        limit = max(1, min(int(limit), 500))
        conds = [IncidentModel.tenant_id == self.tenant_id]
        if status:
            conds.append(IncidentModel.status == str(status).upper())
        async with self.db.session() as s:
            r = await s.execute(
                select(IncidentModel)
                .where(*conds)
                .order_by(IncidentModel.last_seen.desc())
                .limit(limit)
            )
            return list(r.scalars().all())

    async def open_count(self) -> int:
        async with self.db.session() as s:
            r = await s.execute(
                select(IncidentModel.id).where(
                    IncidentModel.tenant_id == self.tenant_id,
                    IncidentModel.status == "OPEN",
                )
            )
            return len(r.all())

    async def open_recurring(
        self, *, min_count: int, window_days: int
    ) -> list[IncidentModel]:
        """P.92 Part C — open incidents meeting the repair-ticket rule."""
        cutoff = (
            datetime.now(UTC) - timedelta(days=int(window_days))
        ).replace(tzinfo=None)
        async with self.db.session() as s:
            r = await s.execute(
                select(IncidentModel).where(
                    IncidentModel.tenant_id == self.tenant_id,
                    IncidentModel.status == "OPEN",
                    IncidentModel.count >= int(min_count),
                    IncidentModel.last_seen >= cutoff,
                )
            )
            return list(r.scalars().all())

    async def prune(
        self, *, older_than_days: int = 365, keep_open: bool = True
    ) -> int:
        """Drop stale rows. Open incidents are kept by default — an
        unresolved problem does not expire."""
        cutoff = (
            datetime.now(UTC) - timedelta(days=int(older_than_days))
        ).replace(tzinfo=None)
        async with self.db.session() as s:
            conds = [
                IncidentModel.tenant_id == self.tenant_id,
                IncidentModel.last_seen < cutoff,
            ]
            if keep_open:
                conds.append(IncidentModel.status != "OPEN")
            r = await s.execute(select(IncidentModel).where(*conds))
            rows = list(r.scalars().all())
            for row in rows:
                await s.delete(row)
            await s.commit()
            return len(rows)
