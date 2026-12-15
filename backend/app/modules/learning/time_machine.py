"""Time machine — snapshot writer + replay-from-state (P.27.A).

The operator should be able to ask "show me bot state at 14:30 ET
yesterday" and get a deterministic snapshot. Three primitives compose
to give them that:

  1. **Periodic snapshots** — every 30 min during RTH plus once at
     EOD, the `SnapshotWriter.capture()` method dumps the current
     `engine_state` + per-factor IC + tunable-param overrides into
     `learning_state_snapshots`.
  2. **Replay** — given a target timestamp, `TimeMachine.snapshot_at()`
     loads the most recent snapshot ≤ ts and overlays any audit log
     entries between snapshot ts and target ts.
  3. **Diff** — given two timestamps, `TimeMachine.diff()` returns
     the audit rows + state changes between them, so the operator can
     answer "what changed yesterday?"

Pure-mostly: snapshot capture is the only writer; everything else is
read-only. Replay never mutates production state — its output is a
view.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import structlog

log = structlog.get_logger("learning.time_machine")


# Keys we capture from `engine_state` for the snapshot. New keys must
# be added here (and tests that assert their presence in the payload
# will catch any drift).
_SNAPSHOT_KEYS: tuple[str, ...] = (
    "adaptive_weights",
    "ic_tracker_state",
    "tier",
    "progress_to_full",
    "consecutive_rejections",
    "optimizer_state",
    "current_regime",
    "kill_paused",
    "mode",
    "live_ramp_state",
    "self_refine_last_run",
    "llm_spend_daily",
)


# Strategy ids whose tuned params we capture (new ones extend
# automatically because the keys are name-prefixed).
_TUNED_PARAM_KEY_PREFIX = "strategy_"
_TUNED_PARAM_KEY_SUFFIX = "_tuned_params"


@dataclass(slots=True)
class SnapshotPayload:
    """In-memory representation of one snapshot's `payload_json`."""

    engine_state: dict[str, Any] = field(default_factory=dict)
    factor_ic: list[dict[str, Any]] = field(default_factory=list)
    tunable_params: dict[str, dict[str, float]] = field(default_factory=dict)


class SnapshotWriter:
    """Captures the current learning state into `learning_state_snapshots`.

    Called by the lifespan periodic task + on operator-triggered "force
    snapshot" + before any Tier-2/4 apply that would write a large
    state change (so the operator can revert).
    """

    def __init__(
        self,
        *,
        snapshot_repo,
        engine_state_repo,
        adaptive_learner=None,
    ):
        self.snapshot_repo = snapshot_repo
        self.engine_state_repo = engine_state_repo
        self.adaptive_learner = adaptive_learner

    async def capture(
        self, *, source: str = "periodic"
    ) -> int | None:
        """Write a `kind=full` snapshot. Returns the row id, or None
        if the writer can't reach its dependencies (e.g. test mode)."""
        if self.snapshot_repo is None or self.engine_state_repo is None:
            return None
        try:
            payload = await self._build_payload()
        except Exception as e:
            log.error("time_machine.capture_err", err=str(e))
            return None
        try:
            return await self.snapshot_repo.write(
                kind="full",
                payload={
                    "engine_state": payload.engine_state,
                    "factor_ic": payload.factor_ic,
                    "tunable_params": payload.tunable_params,
                },
                source=source,
            )
        except Exception as e:
            log.error("time_machine.write_err", err=str(e))
            return None

    async def _build_payload(self) -> SnapshotPayload:
        engine_state: dict[str, Any] = {}
        for key in _SNAPSHOT_KEYS:
            try:
                v = await self.engine_state_repo.get(key)
            except Exception:
                v = None
            if v is not None:
                engine_state[key] = v

        # Tunable param overrides — name-prefixed keys.
        tunable: dict[str, dict[str, float]] = {}
        try:
            keys = await self.engine_state_repo.all_keys()
        except Exception:
            keys = []
        for key in keys:
            if key.startswith(_TUNED_PARAM_KEY_PREFIX) and key.endswith(
                _TUNED_PARAM_KEY_SUFFIX
            ):
                strategy_id = key[
                    len(_TUNED_PARAM_KEY_PREFIX) : -len(_TUNED_PARAM_KEY_SUFFIX)
                ]
                try:
                    blob = await self.engine_state_repo.get(key)
                except Exception:
                    blob = None
                if isinstance(blob, dict):
                    tunable[strategy_id] = {
                        k: float(v)
                        for k, v in blob.items()
                        if isinstance(v, (int, float))
                    }

        # Per-factor IC snapshot.
        factor_ic: list[dict[str, Any]] = []
        if self.adaptive_learner is not None and hasattr(
            self.adaptive_learner, "ic"
        ):
            try:
                factor_ic = list(self.adaptive_learner.ic.snapshot())
            except Exception:
                factor_ic = []

        return SnapshotPayload(
            engine_state=engine_state,
            factor_ic=factor_ic,
            tunable_params=tunable,
        )


class TimeMachine:
    """Read-only replay + diff. Operator-facing API surface."""

    def __init__(
        self,
        *,
        snapshot_repo,
        audit_repo=None,
    ):
        self.snapshot_repo = snapshot_repo
        self.audit_repo = audit_repo

    async def snapshot_at(self, ts: datetime) -> dict[str, Any]:
        """Return the closest snapshot ≤ `ts`.

        For now we don't replay audit rows on top — the snapshot
        cadence (30-min) is fine-grained enough for operator
        purposes and replay-with-overlay is its own complexity.
        """
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=UTC)
        row = await self.snapshot_repo.latest_before(
            ts=ts, kind="full"
        )
        if row is None:
            return {
                "status": "no_snapshot",
                "requested_ts": ts.isoformat(),
                "snapshot": None,
                "audit_overlay": [],
            }
        # Audit rows between snapshot ts and requested ts give the
        # operator visibility into what happened in the intervening
        # window — useful for "almost-realtime" queries near the
        # current moment.
        overlay: list[dict[str, Any]] = []
        if self.audit_repo is not None and row.ts is not None:
            from sqlalchemy import select

            from app.db.models import AuditLogModel

            db = getattr(self.audit_repo, "db", None)
            if db is not None:
                snap_ts = row.ts
                if snap_ts.tzinfo is None:
                    snap_ts = snap_ts.replace(tzinfo=UTC)
                target = ts
                async with db.session() as s:
                    r = await s.execute(
                        select(AuditLogModel)
                        .where(AuditLogModel.ts >= snap_ts.replace(tzinfo=None))
                        .where(AuditLogModel.ts <= target.replace(tzinfo=None))
                        .order_by(AuditLogModel.id.asc())
                        .limit(200)
                    )
                    overlay = [
                        {
                            "id": int(a.id),
                            "ts": a.ts.isoformat() if a.ts else None,
                            "action": a.action,
                            "user": a.user,
                            "payload": a.payload_json or {},
                        }
                        for a in r.scalars().all()
                    ]
        return {
            "status": "ok",
            "requested_ts": ts.isoformat(),
            "snapshot": {
                "id": int(row.id),
                "ts": row.ts.isoformat() if row.ts else None,
                "kind": row.kind,
                "source": row.source,
                "payload": row.payload_json or {},
            },
            "audit_overlay": overlay,
            "audit_overlay_count": len(overlay),
        }

    async def diff(
        self, *, ts_from: datetime, ts_to: datetime
    ) -> dict[str, Any]:
        """Return audit rows + snapshot diffs between two timestamps."""
        if ts_from.tzinfo is None:
            ts_from = ts_from.replace(tzinfo=UTC)
        if ts_to.tzinfo is None:
            ts_to = ts_to.replace(tzinfo=UTC)
        snap_from = await self.snapshot_repo.latest_before(
            ts=ts_from, kind="full"
        )
        snap_to = await self.snapshot_repo.latest_before(
            ts=ts_to, kind="full"
        )

        audit_rows: list[dict[str, Any]] = []
        if self.audit_repo is not None:
            from sqlalchemy import select

            from app.db.models import AuditLogModel

            db = getattr(self.audit_repo, "db", None)
            if db is not None:
                async with db.session() as s:
                    r = await s.execute(
                        select(AuditLogModel)
                        .where(
                            AuditLogModel.ts >= ts_from.replace(tzinfo=None)
                        )
                        .where(
                            AuditLogModel.ts <= ts_to.replace(tzinfo=None)
                        )
                        .order_by(AuditLogModel.id.asc())
                        .limit(500)
                    )
                    audit_rows = [
                        {
                            "id": int(a.id),
                            "ts": a.ts.isoformat() if a.ts else None,
                            "action": a.action,
                            "user": a.user,
                            "payload": a.payload_json or {},
                        }
                        for a in r.scalars().all()
                    ]

        return {
            "status": "ok",
            "ts_from": ts_from.isoformat(),
            "ts_to": ts_to.isoformat(),
            "snapshot_from": _serialize_snap(snap_from),
            "snapshot_to": _serialize_snap(snap_to),
            "engine_state_diff": diff_payloads(
                _payload_of(snap_from), _payload_of(snap_to)
            ),
            "audit_rows": audit_rows,
            "audit_rows_count": len(audit_rows),
        }


# ─────────────────────────── helpers ───────────────────────────


def _serialize_snap(row) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "id": int(row.id),
        "ts": row.ts.isoformat() if row.ts else None,
        "kind": row.kind,
        "source": row.source,
    }


def _payload_of(row) -> dict[str, Any]:
    if row is None:
        return {}
    p = row.payload_json or {}
    return p.get("engine_state", {}) if isinstance(p, dict) else {}


def diff_payloads(
    before: dict[str, Any], after: dict[str, Any]
) -> dict[str, Any]:
    """Recursive shallow diff of two engine_state payloads.

    Returns:
        added: keys present only in `after`
        removed: keys present only in `before`
        changed: {key: {from, to}} for keys whose values differ
    """
    added: list[str] = []
    removed: list[str] = []
    changed: dict[str, dict[str, Any]] = {}

    before_keys = set(before.keys())
    after_keys = set(after.keys())
    for k in sorted(after_keys - before_keys):
        added.append(k)
    for k in sorted(before_keys - after_keys):
        removed.append(k)
    for k in sorted(after_keys & before_keys):
        if before[k] != after[k]:
            changed[k] = {"from": before[k], "to": after[k]}
    return {"added": added, "removed": removed, "changed": changed}
