"""P.43.A1 — AuditLogger durability (fsync on every recorded row).

A plain `with open(...)` flushes Python's buffer on close but does
not force the OS page cache to disk. For a compliance audit trail a
hard crash in that window can lose or truncate the last row, so
`AuditLogger.record()` now calls `f.flush()` + `os.fsync()` before
the handle closes. These tests prove the fsync happens and the row
is on disk the moment `record()` returns.
"""
from __future__ import annotations
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from app.modules.audit.audit_logger import AuditLogger


def _logger(tmp_path: Path) -> AuditLogger:
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir(parents=True, exist_ok=True)
    return AuditLogger(audit_dir=audit_dir)


@pytest.mark.asyncio
async def test_record_fsyncs_the_jsonl_file(tmp_path: Path):
    """record() must call os.fsync on the audit JSONL file handle."""
    logger = _logger(tmp_path)
    real_fsync = __import__("os").fsync
    seen: list[int] = []

    def _spy(fd: int) -> None:
        seen.append(fd)
        real_fsync(fd)

    with patch("app.modules.audit.audit_logger.os.fsync", _spy):
        await logger.record(action="TEST_ACTION", user="system",
                             payload={"k": "v"})

    assert seen, "os.fsync was not called during record()"


@pytest.mark.asyncio
async def test_recorded_row_is_on_disk_immediately(tmp_path: Path):
    """After record() returns, the row is readable from the JSONL
    file — no buffered-but-unwritten window."""
    logger = _logger(tmp_path)
    await logger.record(action="STRATEGY_ENABLED", user="JM",
                        payload={"strategy_id": "MOMENTUM_V2"})

    files = list((tmp_path / "audit").glob("*.jsonl"))
    assert len(files) == 1
    lines = [
        l for l in files[0].read_text(encoding="utf-8").splitlines()
        if l.strip()
    ]
    assert len(lines) == 1
    row = json.loads(lines[0])
    assert row["action"] == "STRATEGY_ENABLED"
    assert row["user"] == "JM"
    assert "entry_hash" in row


@pytest.mark.asyncio
async def test_fsync_failure_does_not_crash_record(tmp_path: Path):
    """If os.fsync raises (exotic filesystem), record() must not
    propagate — the audit write is best-effort-durable, never fatal."""
    logger = _logger(tmp_path)

    def _boom(fd: int) -> None:
        raise OSError("fsync unsupported")

    with patch("app.modules.audit.audit_logger.os.fsync", _boom):
        # Must not raise.
        entry = await logger.record(action="TEST_ACTION", user="system",
                                    payload={})
    assert entry.action == "TEST_ACTION"
