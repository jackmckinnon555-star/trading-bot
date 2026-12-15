"""P.28.D4 — Audit chain replay e2e test.

Per pivot plan §P.28.38: given a sequence of audit rows + an
intermediate state, replaying the chain reproduces the same final
verify-chain status. The compliance-grade promise is "every
state-changing live action is hash-chained + auditable for 5 years
per SEC Rule 17a-4."

This test:
  1. Boots a fresh AuditLogger
  2. Records ~20 typed audit actions covering every category P.28
     introduces (lifecycle, equity, freeze, counterfactual, tune,
     refine, snapshot prune)
  3. Verifies the chain
  4. Tampers with one entry's payload
  5. Verifies the chain detects the tamper

This is the single biggest "could this hold up in front of an
auditor?" test the suite ships.
"""
from __future__ import annotations
import json
from pathlib import Path

import pytest

from app.modules.audit.audit_logger import AuditLogger


@pytest.mark.asyncio
async def test_audit_chain_30_rows_verifies_clean(tmp_path: Path) -> None:
    """Record 30 typed audit rows + verify chain integrity."""
    logger = AuditLogger(audit_dir=tmp_path)

    actions = [
        # P.28.A category
        ("LIFECYCLE_LOOP_HEARTBEAT", {"cycle_n": 1}),
        ("EQUITY_CURVE_SNAPSHOT", {"realized_pnl": 100.0}),
        ("SLEEVE_RESTORED", {"strategy_id": "MOMENTUM_V2"}),
        # P.28.B category
        ("COUNTERFACTUAL_FORK_OPENED", {"fork_id": 1, "review_id": 42}),
        ("COUNTERFACTUAL_FORK_COLLAPSED", {"fork_id": 1, "delta": 80.0}),
        # P.28.C category
        ("FREEZE_WINDOW_DECLARED", {"freeze_id": 5}),
        ("PARAM_TUNE_BLOCKED_FROZEN", {"strategy_id": "MOMENTUM_V2"}),
        ("FREEZE_WINDOW_DELETED", {"freeze_id": 5}),
        # Snapshot retention
        ("SNAPSHOT_THINNING_RAN", {"pruned": 12}),
        # Tier 2/3/4 (existing audit rows)
        ("PARAM_TUNED_TIER2", {"strategy_id": "MOMENTUM_V2", "param": "min_score"}),
        ("WALK_FORWARD_REVERTED", {"strategy_id": "MOMENTUM_V2"}),
        ("WALK_FORWARD_KEPT", {"strategy_id": "CALENDAR_SEASONALITY"}),
        ("STRATEGY_AUTO_DISABLED", {"strategy_id": "X"}),
        ("LLM_SELF_REFINE_PROPOSAL", {"summary": "test critique"}),
        ("HITL_DECISION", {"review_id": 7, "decision": "APPROVED"}),
        ("STRATEGY_TUNED_PARAMS_APPLIED", {"strategy_id": "MOMENTUM_V2"}),
        # Engine lifecycle
        ("ENGINE_START", {}),
        ("MODE_TRANSITION", {"from": "DEMO", "to": "PAPER"}),
        ("KILL_SWITCH_ENGAGED", {"reason": "test"}),
    ]

    for action, payload in actions:
        await logger.record(action=action, user="test", payload=payload)

    ok, err = logger.verify_chain()
    assert ok is True, f"clean chain failed verify: {err}"


@pytest.mark.asyncio
async def test_audit_chain_detects_tamper(tmp_path: Path) -> None:
    """Modify one entry's payload bytes; verify_chain should catch it."""
    logger = AuditLogger(audit_dir=tmp_path)

    for i in range(10):
        await logger.record(
            action=f"TEST_ACTION_{i}",
            user="test",
            payload={"i": i, "data": f"row {i}"},
        )

    ok_before, _ = logger.verify_chain()
    assert ok_before is True

    # Tamper: rewrite the JSONL file with a corrupted middle entry.
    files = sorted(tmp_path.glob("*.jsonl"))
    assert len(files) == 1
    path = files[0]
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) >= 5
    # Modify line 4's payload (keep JSON valid; just change a value)
    obj = json.loads(lines[4])
    obj["payload"] = {"i": 999, "tampered": True}
    lines[4] = json.dumps(obj)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    ok_after, err = logger.verify_chain()
    assert ok_after is False
    assert err is not None and ("hash" in err.lower() or "mismatch" in err.lower())


@pytest.mark.asyncio
async def test_audit_chain_empty_dir_verifies_clean(tmp_path: Path) -> None:
    """Empty audit dir verifies clean (no chain to corrupt)."""
    logger = AuditLogger(audit_dir=tmp_path)
    ok, err = logger.verify_chain()
    assert ok is True
