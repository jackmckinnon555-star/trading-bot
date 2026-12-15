"""Audit chain verify max_entries cap (P.41.G G8).

Verifies the soft cap so /api/audit/verify-chain doesn't hang on
year-end-grade chains during routine dashboard polling. Pass
`max_entries=None` for full verify on operator request.
"""
from __future__ import annotations
import json
from pathlib import Path

from app.modules.audit.audit_logger import AuditLogger, hash_entry, GENESIS_HASH


def _write_chain(path: Path, n: int, *, corrupt_at: int | None = None) -> None:
    """Append n valid hash-chained entries to path. If corrupt_at is set,
    overwrite that entry's hash so verify_chain fails when it reaches it.
    """
    prev = GENESIS_HASH
    with path.open("w") as f:
        for i in range(n):
            payload = {
                "ts": f"2026-05-08T13:{i // 60:02}:{i % 60:02}+00:00",
                "action": "TEST_ACTION",
                "user": "system",
                "payload": {"i": i},
                "prev_hash": prev,
            }
            entry_hash = hash_entry(payload, prev)
            if corrupt_at is not None and i == corrupt_at:
                entry_hash = "deadbeef" * 8  # deterministic invalid
            row = {**payload, "entry_hash": entry_hash}
            f.write(json.dumps(row) + "\n")
            prev = entry_hash if (corrupt_at is None or i != corrupt_at) else entry_hash


def _logger(tmp_path: Path) -> AuditLogger:
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir(parents=True, exist_ok=True)
    return AuditLogger(audit_dir=audit_dir)


def test_verify_chain_default_cap_stops_after_n(tmp_path: Path):
    """At default cap (5000), a 6000-entry corrupted-at-row-5500 file
    still verifies clean — the corruption is past the cap."""
    log = _logger(tmp_path)
    chain_path = tmp_path / "audit" / "test.jsonl"
    _write_chain(chain_path, n=6000, corrupt_at=5500)
    ok, detail = log.verify_chain(chain_path)
    assert ok is True, f"expected default-cap verify to pass; got {detail}"
    assert detail is None


def test_verify_chain_full_pass_catches_corruption(tmp_path: Path):
    """With max_entries=None, the full pass DOES walk to the corruption."""
    log = _logger(tmp_path)
    chain_path = tmp_path / "audit" / "test.jsonl"
    _write_chain(chain_path, n=6000, corrupt_at=5500)
    ok, detail = log.verify_chain(chain_path, max_entries=None)
    assert ok is False
    assert detail is not None
    assert "5501" in detail or "5500" in detail or "hash" in detail.lower()


def test_verify_chain_short_chain_under_cap_uses_full(tmp_path: Path):
    """Cap should be a no-op for chains shorter than the cap."""
    log = _logger(tmp_path)
    chain_path = tmp_path / "audit" / "test.jsonl"
    _write_chain(chain_path, n=10, corrupt_at=None)
    ok, detail = log.verify_chain(chain_path)
    assert ok is True
    assert detail is None


def test_verify_chain_default_cap_constant(tmp_path: Path):
    """The class constant is exposed so /api/audit/verify-chain can
    reference it for the ?full=1 toggle."""
    assert AuditLogger.DEFAULT_VERIFY_MAX_ENTRIES == 5000
