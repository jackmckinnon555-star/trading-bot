"""P.28.A6 — HeartbeatRepo unit tests.

Verifies the periodic-task health tracking abstraction used by the
new lifespan loops + the `/api/health/tasks` endpoint.
"""
from __future__ import annotations
from datetime import datetime, timezone, timedelta

import pytest

from app.db.repos.heartbeat_repo import HeartbeatRepo, HeartbeatRow


class _FakeEngineState:
    """In-memory shim for engine_state_repo tests."""

    def __init__(self) -> None:
        self.store: dict[str, object] = {}

    async def get(self, key: str):
        return self.store.get(key)

    async def set(self, key: str, value) -> None:
        self.store[key] = value


@pytest.mark.asyncio
async def test_bump_records_heartbeat() -> None:
    repo = HeartbeatRepo(engine_state_repo=_FakeEngineState())
    await repo.bump("test_loop", expected_interval_s=60)
    rows = await repo.list_all()
    assert len(rows) == 1
    assert rows[0].name == "test_loop"
    assert rows[0].alive is True
    assert rows[0].expected_interval_s == 60
    assert rows[0].last_heartbeat_unix > 0


@pytest.mark.asyncio
async def test_alive_when_within_2x_interval() -> None:
    repo = HeartbeatRepo(engine_state_repo=_FakeEngineState())
    await repo.bump("fresh", expected_interval_s=60)
    rows = await repo.list_all()
    # Fresh tick — strictly < 2 × 60s, alive.
    assert all(r.alive for r in rows)


@pytest.mark.asyncio
async def test_dead_when_heartbeat_stale() -> None:
    fake = _FakeEngineState()
    # Inject a stale heartbeat from 5 minutes ago with 60s expected interval.
    stale_ts = datetime.now(timezone.utc) - timedelta(minutes=5)
    fake.store["lifespan_task_heartbeats"] = {
        "stale_loop": {
            "last_heartbeat_unix": stale_ts.timestamp(),
            "last_heartbeat_iso": stale_ts.isoformat(),
            "expected_interval_s": 60,
        }
    }
    repo = HeartbeatRepo(engine_state_repo=fake)
    rows = await repo.list_all()
    assert len(rows) == 1
    assert rows[0].name == "stale_loop"
    # 5 min > 2 × 60s, so should be marked dead.
    assert rows[0].alive is False


@pytest.mark.asyncio
async def test_persists_across_get_calls() -> None:
    fake = _FakeEngineState()
    repo = HeartbeatRepo(engine_state_repo=fake)
    await repo.bump("loop_a", expected_interval_s=30)
    await repo.bump("loop_b", expected_interval_s=120)
    # New repo instance reading the same backing store
    repo2 = HeartbeatRepo(engine_state_repo=fake)
    rows = await repo2.list_all()
    names = sorted(r.name for r in rows)
    assert names == ["loop_a", "loop_b"]


@pytest.mark.asyncio
async def test_get_returns_specific_row() -> None:
    repo = HeartbeatRepo(engine_state_repo=_FakeEngineState())
    await repo.bump("alpha", expected_interval_s=30)
    await repo.bump("beta", expected_interval_s=60)
    row = await repo.get("alpha")
    assert row is not None
    assert row.name == "alpha"
    assert row.expected_interval_s == 30
    missing = await repo.get("gamma")
    assert missing is None


@pytest.mark.asyncio
async def test_dataclass_shape() -> None:
    """HeartbeatRow is the contract /api/health/tasks serializes."""
    fake = _FakeEngineState()
    repo = HeartbeatRepo(engine_state_repo=fake)
    await repo.bump("shape_test", expected_interval_s=60)
    rows = await repo.list_all()
    assert isinstance(rows[0], HeartbeatRow)
    # Required fields all populated
    assert rows[0].last_heartbeat_iso  # non-empty
    assert isinstance(rows[0].alive, bool)


@pytest.mark.asyncio
async def test_bump_zero_interval_preserves_prior() -> None:
    """When bump() is called with `expected_interval_s=0` (the default),
    the prior interval is preserved — useful when a loop wants to tick
    without re-asserting its cadence."""
    repo = HeartbeatRepo(engine_state_repo=_FakeEngineState())
    await repo.bump("loop_x", expected_interval_s=120)
    await repo.bump("loop_x")  # zero default → keep 120
    row = await repo.get("loop_x")
    assert row.expected_interval_s == 120


@pytest.mark.asyncio
async def test_retired_report_crons_are_not_listed_and_are_purged() -> None:
    """P.101 review 17 — the three pre-P.48 report crons no longer run, so
    their persisted heartbeats must not read as dead tasks."""
    state = _FakeEngineState()
    old = (datetime.now(timezone.utc) - timedelta(days=90)).timestamp()
    state.store["lifespan_task_heartbeats"] = {
        name: {"last_heartbeat_unix": old, "last_heartbeat_iso": "x",
               "expected_interval_s": 3600}
        for name in ("baseline_weekly_report", "baseline_monthly_report",
                     "baseline_annual_report", "report_scheduler")
    }
    repo = HeartbeatRepo(engine_state_repo=state)
    names = [r.name for r in await repo.list_all()]
    assert names == ["report_scheduler"]
    await repo.bump("report_scheduler", expected_interval_s=60)
    assert set(state.store["lifespan_task_heartbeats"]) == {"report_scheduler"}


@pytest.mark.asyncio
async def test_alive_with_zero_interval_falls_back_to_1h() -> None:
    """Loops that never declare cadence get a 1h staleness tolerance."""
    fake = _FakeEngineState()
    # Heartbeat from 2 minutes ago, no declared interval.
    stale_ts = datetime.now(timezone.utc) - timedelta(minutes=2)
    fake.store["lifespan_task_heartbeats"] = {
        "no_cadence_loop": {
            "last_heartbeat_unix": stale_ts.timestamp(),
            "last_heartbeat_iso": stale_ts.isoformat(),
            "expected_interval_s": 0,
        }
    }
    repo = HeartbeatRepo(engine_state_repo=fake)
    rows = await repo.list_all()
    # 2 min < 1h fallback tolerance → still alive
    assert rows[0].alive is True
