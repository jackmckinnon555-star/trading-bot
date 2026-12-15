"""Unit tests for the P.27.A time machine.

Drives `SnapshotWriter` + `TimeMachine` against a fake repo so we
exercise the capture / replay / diff logic without a real DB.
"""
from __future__ import annotations
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import pytest

from app.modules.learning.time_machine import (
    SnapshotWriter,
    TimeMachine,
    diff_payloads,
)


# ─────────────────────────── fakes ───────────────────────────


class _FakeStateRepo:
    def __init__(self, store: dict[str, Any] | None = None) -> None:
        self.store: dict[str, Any] = dict(store or {})

    async def get(self, key: str) -> Any:
        return self.store.get(key)

    async def set(self, key: str, value: Any) -> None:
        self.store[key] = value

    async def all_keys(self) -> list[str]:
        return list(self.store.keys())


class _FakeSnapshotRow:
    def __init__(
        self,
        *,
        id_: int,
        ts: datetime,
        kind: str,
        source: str,
        payload: dict[str, Any],
    ) -> None:
        self.id = id_
        self.ts = ts
        self.kind = kind
        self.source = source
        self.payload_json = payload


class _FakeSnapshotRepo:
    def __init__(self) -> None:
        self.rows: list[_FakeSnapshotRow] = []
        self.next_id = 1

    async def write(
        self,
        *,
        kind: str,
        payload: dict[str, Any] | None,
        source: str = "periodic",
    ) -> int:
        row = _FakeSnapshotRow(
            id_=self.next_id,
            ts=datetime.now(timezone.utc).replace(tzinfo=None),
            kind=kind,
            source=source,
            payload=payload or {},
        )
        self.rows.append(row)
        self.next_id += 1
        return row.id

    async def latest_before(
        self, *, ts: datetime, kind: str = "engine_state"
    ) -> _FakeSnapshotRow | None:
        if ts.tzinfo is not None:
            ts = ts.astimezone(timezone.utc).replace(tzinfo=None)
        candidates = [
            r for r in self.rows if r.kind == kind and r.ts <= ts
        ]
        if not candidates:
            return None
        return max(candidates, key=lambda r: r.ts)


# ─────────────────────────── SnapshotWriter ───────────────────────────


@pytest.mark.asyncio
async def test_capture_writes_engine_state_keys():
    state = _FakeStateRepo({
        "adaptive_weights": {"a": 1.0},
        "tier": "TIER_2_DEVELOPING",
        "mode": "DEMO",
        "strategy_MOMENTUM_V2_tuned_params": {"max_spread_bps": 7.2},
        "irrelevant_key": "should_not_appear",
    })
    snaps = _FakeSnapshotRepo()
    learner = SimpleNamespace(
        ic=SimpleNamespace(
            snapshot=lambda: [
                {"factor_id": "f1", "rolling_ic": 0.04, "n_trades": 60, "muted": 0},
            ]
        )
    )
    writer = SnapshotWriter(
        snapshot_repo=snaps,
        engine_state_repo=state,
        adaptive_learner=learner,
    )
    snap_id = await writer.capture(source="manual")
    assert snap_id == 1
    row = snaps.rows[0]
    assert row.kind == "full"
    assert row.source == "manual"
    es = row.payload_json["engine_state"]
    # Whitelisted keys present.
    assert es.get("adaptive_weights") == {"a": 1.0}
    assert es.get("tier") == "TIER_2_DEVELOPING"
    assert es.get("mode") == "DEMO"
    # Non-whitelisted key dropped.
    assert "irrelevant_key" not in es
    # Tunable param overrides extracted.
    tunable = row.payload_json["tunable_params"]
    assert tunable.get("MOMENTUM_V2", {}).get("max_spread_bps") == 7.2
    # Factor IC included.
    assert len(row.payload_json["factor_ic"]) == 1


@pytest.mark.asyncio
async def test_capture_handles_missing_learner():
    state = _FakeStateRepo({"mode": "DEMO"})
    snaps = _FakeSnapshotRepo()
    writer = SnapshotWriter(
        snapshot_repo=snaps,
        engine_state_repo=state,
        adaptive_learner=None,
    )
    snap_id = await writer.capture()
    assert snap_id == 1
    assert snaps.rows[0].payload_json["factor_ic"] == []


@pytest.mark.asyncio
async def test_capture_returns_none_when_repos_missing():
    writer = SnapshotWriter(
        snapshot_repo=None,
        engine_state_repo=None,
    )
    snap_id = await writer.capture()
    assert snap_id is None


# ─────────────────────────── TimeMachine.snapshot_at ───────────────────────────


@pytest.mark.asyncio
async def test_snapshot_at_returns_no_snapshot_when_empty():
    snaps = _FakeSnapshotRepo()
    machine = TimeMachine(snapshot_repo=snaps, audit_repo=None)
    out = await machine.snapshot_at(datetime.now(timezone.utc))
    assert out["status"] == "no_snapshot"
    assert out["snapshot"] is None
    assert out["audit_overlay"] == []


@pytest.mark.asyncio
async def test_snapshot_at_returns_latest_before():
    snaps = _FakeSnapshotRepo()
    state = _FakeStateRepo({"mode": "DEMO"})
    writer = SnapshotWriter(
        snapshot_repo=snaps, engine_state_repo=state
    )
    # Two snapshots with different ts.
    await writer.capture(source="periodic")
    snaps.rows[0].ts = datetime(2026, 4, 28, 14, 30)
    await writer.capture(source="periodic")
    snaps.rows[1].ts = datetime(2026, 4, 28, 15, 0)

    machine = TimeMachine(snapshot_repo=snaps, audit_repo=None)
    # Asking for 14:45 → returns the 14:30 snapshot.
    target = datetime(2026, 4, 28, 14, 45, tzinfo=timezone.utc)
    out = await machine.snapshot_at(target)
    assert out["status"] == "ok"
    assert out["snapshot"]["id"] == 1


# ─────────────────────────── diff_payloads ───────────────────────────


def test_diff_payloads_added_removed_changed():
    before = {"a": 1, "b": 2, "c": 3}
    after = {"b": 2, "c": 99, "d": 4}
    out = diff_payloads(before, after)
    assert out["added"] == ["d"]
    assert out["removed"] == ["a"]
    assert out["changed"] == {"c": {"from": 3, "to": 99}}


def test_diff_payloads_handles_nested():
    before = {"k": {"nested": 1}}
    after = {"k": {"nested": 2}}
    out = diff_payloads(before, after)
    assert "k" in out["changed"]
    assert out["changed"]["k"]["from"] == {"nested": 1}
    assert out["changed"]["k"]["to"] == {"nested": 2}


def test_diff_payloads_no_changes():
    before = {"a": 1}
    out = diff_payloads(before, dict(before))
    assert out == {"added": [], "removed": [], "changed": {}}


# ─────────────────────────── TimeMachine.diff ───────────────────────────


@pytest.mark.asyncio
async def test_diff_returns_two_endpoints():
    snaps = _FakeSnapshotRepo()
    state = _FakeStateRepo({"mode": "DEMO"})
    writer = SnapshotWriter(
        snapshot_repo=snaps, engine_state_repo=state
    )
    await writer.capture()
    snaps.rows[0].ts = datetime(2026, 4, 28, 14, 0)
    state.store["mode"] = "PAPER"
    await writer.capture()
    snaps.rows[1].ts = datetime(2026, 4, 28, 15, 0)

    machine = TimeMachine(snapshot_repo=snaps, audit_repo=None)
    out = await machine.diff(
        ts_from=datetime(2026, 4, 28, 14, 0, tzinfo=timezone.utc),
        ts_to=datetime(2026, 4, 28, 15, 0, tzinfo=timezone.utc),
    )
    assert out["status"] == "ok"
    assert out["snapshot_from"]["id"] == 1
    assert out["snapshot_to"]["id"] == 2
    # mode key changed between snapshots.
    assert "mode" in out["engine_state_diff"]["changed"]
