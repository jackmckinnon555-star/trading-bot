"""P.92 diff review — the confirmed defects, pinned.

The review pointed three finders + two skeptic lenses at the P.92 code the
day it was written. Confirmed (2/2 each, one empirically reproduced):

  R1 HIGH — the wiring-gap announce-once dedupe was keyed on the gap key
     alone, so a gap that was amber in PAPER and turned RED on the switch
     to LIVE was silently skipped: no WIRING_GAP_CRITICAL, no alert, no
     incident — the alert muted exactly when the control started guarding
     real money. Two secondary defects in the same lines: the dedupe entry
     was consumed BEFORE the audit write succeeded, and a healed-then-
     recurring gap was never re-announced.
  R2 MED — every tickets-dict mutation was a whole-dict read-modify-write
     on the engine_state KV with awaited audit writes in the middle; an
     operator dismiss racing the generator was silently reverted to OPEN.
  R3 MED — the 10-minute ops loop could evaluate the HALF-rebuilt state
     mid-soft_restart (orchestrator re-pointed, _rewire_* not yet run,
     an awaited broker call in between) → false gap audits + consumed
     announce-once entries for the real P.79 R8/R10 regressions.

Plus the unverified-but-real tail: the dead DATA_FEED recovery pair
(degraded incidents were never CREATED), the stale cached open count
after a resolve, and the concurrent-first-upsert retry.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.modules.ops import repair_tickets as rt
from app.modules.ops import wiring_check
from app.modules.ops.incident_ingest import make_critical_audit_fanout
from app.modules.ops.wiring_check import run_wiring_check


@pytest.fixture(autouse=True)
def _fresh_audited_set():
    wiring_check._AUDITED_GAPS.clear()
    yield
    wiring_check._AUDITED_GAPS.clear()


class _Audit:
    def __init__(self, fail_times: int = 0):
        self.rows: list = []
        self._fail = fail_times

    async def record(self, *, action, user, payload):
        if self._fail > 0:
            self._fail -= 1
            raise RuntimeError("audit write failed")
        self.rows.append((action, payload.get("key")))


def _state_with_gap(mode: str) -> SimpleNamespace:
    """Minimal state with exactly one live_red gap: executor on a
    self-built live lock."""
    executor = SimpleNamespace(
        _live_lock=object(), _live_ceilings=object(), _intraday_margin=object()
    )
    return SimpleNamespace(
        settings=SimpleNamespace(mode=mode),
        orchestrator=None,  # keeps every orchestrator expectation inapplicable
        executor=executor,
        live_lock=object(),  # NOT the executor's — the gap
        live_ceiling_config=executor._live_ceilings,
        intraday_margin=executor._intraday_margin,
        kill_switch=None,
        alpaca=object(),
        reconciler=object(),
        audit_logger=None,
    )


# ───────────── R1: severity escalation re-announces as CRITICAL ───────────


@pytest.mark.asyncio
async def test_amber_to_red_escalation_re_announces_as_critical():
    """The muting bug: audited amber in PAPER, the SAME gap must audit
    again as WIRING_GAP_CRITICAL after the switch to LIVE."""
    audit = _Audit()
    s = _state_with_gap("PAPER")
    await run_wiring_check(s, audit_logger=audit, source="boot")
    assert ("WIRING_GAP", "executor_live_lock") in audit.rows

    s.settings.mode = "LIVE"  # same gap, now guarding real money
    await run_wiring_check(s, audit_logger=audit, source="soft_restart")
    assert ("WIRING_GAP_CRITICAL", "executor_live_lock") in audit.rows


@pytest.mark.asyncio
async def test_failed_audit_write_does_not_permanently_mute():
    """The dedupe entry is consumed only by a SUCCESSFUL record."""
    audit = _Audit(fail_times=1)
    s = _state_with_gap("PAPER")
    await run_wiring_check(s, audit_logger=audit, source="boot")
    assert audit.rows == []  # first attempt failed
    await run_wiring_check(s, audit_logger=audit, source="loop")
    assert ("WIRING_GAP", "executor_live_lock") in audit.rows


@pytest.mark.asyncio
async def test_healed_then_recurring_gap_re_announces():
    audit = _Audit()
    s = _state_with_gap("PAPER")
    await run_wiring_check(s, audit_logger=audit, source="boot")
    assert len(audit.rows) == 1

    s.executor._live_lock = s.live_lock  # healed
    await run_wiring_check(s, audit_logger=audit, source="loop")
    assert len(audit.rows) == 1  # nothing new

    s.executor._live_lock = object()  # genuinely recurs
    await run_wiring_check(s, audit_logger=audit, source="loop")
    assert len(audit.rows) == 2  # re-announced


@pytest.mark.asyncio
async def test_same_severity_still_audits_once():
    audit = _Audit()
    s = _state_with_gap("PAPER")
    for src in ("boot", "loop", "loop"):
        await run_wiring_check(s, audit_logger=audit, source=src)
    assert len(audit.rows) == 1


# ─────────── R3: the checker skips the mid-soft_restart window ────────────


@pytest.mark.asyncio
async def test_non_forced_check_skips_mid_restart_and_keeps_the_old_report():
    audit = _Audit()
    s = _state_with_gap("PAPER")
    await run_wiring_check(s, audit_logger=audit, source="boot")
    before = dict(s.wiring_report)

    s.soft_restart_in_progress = True
    s.executor._live_ceilings = object()  # a NEW (transient) gap mid-rebuild
    r = await run_wiring_check(s, audit_logger=audit, source="loop")
    # untouched: no new audit, cached report unchanged
    assert len(audit.rows) == 1
    assert s.wiring_report == before
    assert {g["key"] for g in r.gaps} == {
        g["key"] for g in before["gaps"]
    }


@pytest.mark.asyncio
async def test_soft_restarts_own_final_check_forces_through():
    audit = _Audit()
    s = _state_with_gap("PAPER")
    s.soft_restart_in_progress = True  # still set — force wins
    await run_wiring_check(
        s, audit_logger=audit, source="soft_restart", force=True
    )
    assert ("WIRING_GAP", "executor_live_lock") in audit.rows


# ─────────────── R2: the tickets lock serializes the writers ──────────────


class _KV:
    def __init__(self):
        self.data = {}

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value):
        self.data[key] = value


class _SlowAudit:
    """Yields the event loop mid-generation — the window the race lived in."""

    async def record(self, *, action, user, payload):
        await asyncio.sleep(0.05)


def _incident(fp="TRADE_CLOSE_FAILED:symbol=AAPL"):
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC).replace(tzinfo=None)
    return SimpleNamespace(
        fingerprint=fp,
        action="TRADE_CLOSE_FAILED",
        count=3,
        first_seen=now - timedelta(days=2),
        last_seen=now,
        last_payload_json={"symbol": "AAPL"},
    )


class _Repo:
    def __init__(self, rows):
        self.rows = rows

    async def open_recurring(self, *, min_count, window_days):
        return self.rows


@pytest.mark.asyncio
async def test_dismiss_during_generation_is_not_reverted():
    """Pre-fix: the generator's stale write-back resurrected the dismissed
    ticket. With the lock, the dismiss serializes AFTER the generation and
    the final state is DISMISSED."""
    kv = _KV()
    state = SimpleNamespace(
        incident_repo=_Repo([_incident()]),
        engine_state_repo=kv,
        audit_logger=_SlowAudit(),
    )
    # Seed the ticket first so the concurrent dismiss has a target.
    assert await rt.generate_repair_tickets(state) == 1
    fp = (await rt.list_tickets(state))[0]["fingerprint"]

    # Second generation (would rewrite the dict) racing a dismiss.
    state.incident_repo.rows = [_incident(), _incident("OTHER:fp")]
    results = await asyncio.gather(
        rt.generate_repair_tickets(state),
        rt.dismiss_ticket(state, fp, note="operator dismissed"),
    )
    assert results[1] is True
    final = {t["fingerprint"]: t for t in await rt.list_tickets(state)}
    assert final[fp]["status"] == "DISMISSED", (
        "the generator's write-back reverted an operator dismissal"
    )
    assert "OTHER:fp" in final  # ... and the new ticket still landed


# ───────── the unverified-but-real tail: dead pair, counts, retry ─────────


class _CountRepo:
    def __init__(self):
        self.upserts: list = []
        self.resolved = 0

    async def upsert_occurrence(self, *, action, payload, severity="CRITICAL"):
        self.upserts.append((action, severity))
        return "fp"

    async def open_count(self):
        return len(self.upserts) - self.resolved

    async def auto_resolve(self, *, recovery_action):
        self.resolved += 1
        return True


class _Sink:
    def __init__(self):
        self.calls: list = []

    async def critical_action(self, action, payload):
        self.calls.append(action)


@pytest.mark.asyncio
async def test_paired_degraded_action_is_ingested_as_warn():
    """DATA_FEED_DEGRADED is not critical, so its incidents were never
    CREATED — making the RECOVERED auto-resolve pair dead code."""
    repo, sink = _CountRepo(), _Sink()
    state = SimpleNamespace(open_incidents=None)
    hook = make_critical_audit_fanout(
        state=state, incident_repo=repo, alert_sink=sink
    )
    await hook("DATA_FEED_DEGRADED", {})
    assert repo.upserts == [("DATA_FEED_DEGRADED", "WARN")]
    assert sink.calls == []  # WARN ingest never alerts
    assert state.open_incidents == 1

    await hook("DATA_FEED_RECOVERED", {})
    assert repo.resolved == 1
    assert state.open_incidents == 0  # count refreshed on auto-resolve too


@pytest.mark.asyncio
async def test_concurrent_first_upserts_both_land(tmp_path):
    """The unique-constraint race: two first occurrences of one fingerprint
    → the loser retries onto the increment branch; no occurrence lost."""
    from app.db.models import Base
    from app.db.repos.incident_repo import IncidentRepo
    from app.db.session import Database

    db = await Database.connect(f"sqlite+aiosqlite:///{tmp_path}/race.db")
    await db.run_pragmas()
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    repo = IncidentRepo(db)
    await asyncio.gather(
        repo.upsert_occurrence(action="TRADE_CLOSE_FAILED", payload={}),
        repo.upsert_occurrence(action="TRADE_CLOSE_FAILED", payload={}),
    )
    rows = await repo.list_recent()
    assert len(rows) == 1
    assert rows[0].count == 2
    await db.close()
