"""P.99 — AuditLogger records when another writer appended to its file.

On 2026-09-10 probes appended rows to the operator's September audit file,
chaining from the operator's last hash. The operator's app then kept chaining
from its OWN last hash, so the file silently forked. The logger now checks the
file's last entry before each append and, when someone else wrote it, adds an
AUDIT_CHAIN_FOREIGN_WRITE_DETECTED row chained from that entry: the file keeps
verifying and the break is visible.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.modules.audit.audit_logger import FOREIGN_WRITE_ACTION, AuditLogger


def _rows(logger: AuditLogger) -> list[dict]:
    text = logger._month_path().read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _actions(logger: AuditLogger) -> list[str]:
    return [r["action"] for r in _rows(logger)]


@pytest.mark.asyncio
async def test_single_writer_never_flags(tmp_path: Path):
    a = AuditLogger(audit_dir=tmp_path)
    for i in range(3):
        await a.record(action="PING", payload={"i": i})
    assert _actions(a) == ["PING", "PING", "PING"]
    assert a.verify_chain(max_entries=None) == (True, None)


@pytest.mark.asyncio
async def test_two_writers_alternating_keep_the_file_verifiable(tmp_path: Path):
    operator = AuditLogger(audit_dir=tmp_path)
    probe = AuditLogger(audit_dir=tmp_path)  # a second process, same folder
    await operator.record(action="OPERATOR_1")
    await probe.record(action="PROBE_1")
    await operator.record(action="OPERATOR_2")

    rows = _rows(operator)
    assert [r["action"] for r in rows] == [
        "OPERATOR_1", FOREIGN_WRITE_ACTION, "PROBE_1",
        FOREIGN_WRITE_ACTION, "OPERATOR_2",
    ]
    assert operator.verify_chain(max_entries=None) == (True, None)

    # The operator's detection row names what it expected and what it found,
    # and chains from the probe's entry — the file's real last line.
    det = rows[3]
    assert det["prev_hash"] == rows[2]["entry_hash"]
    assert det["payload"]["found_file_tail_hash"] == rows[2]["entry_hash"]
    assert det["payload"]["expected_prev_hash"] == rows[0]["entry_hash"]
    assert det["payload"]["file"] == operator._month_path().name


@pytest.mark.asyncio
async def test_own_failed_file_write_is_not_reported_as_foreign(
    tmp_path: Path, monkeypatch
):
    a = AuditLogger(audit_dir=tmp_path)
    await a.record(action="FIRST")
    real_write = a._write_line
    calls = {"n": 0}

    def flaky(path, line):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("disk full")
        return real_write(path, line)

    monkeypatch.setattr(a, "_write_line", flaky)
    await a.record(action="LOST")  # file write fails; the hash still advances
    await a.record(action="THIRD")
    assert FOREIGN_WRITE_ACTION not in _actions(a)


@pytest.mark.asyncio
async def test_restore_that_disagrees_with_the_file_is_linked_on_first_write(
    tmp_path: Path,
):
    first = AuditLogger(audit_dir=tmp_path)
    await first.record(action="IN_FILE")
    tail = _rows(first)[-1]["entry_hash"]

    class _Repo:
        def __init__(self):
            self.inserted: list[str] = []

        async def last_entry(self):
            return {"entry_hash": "f" * 64}  # the DB believes a different tail

        async def insert(self, **kw):
            self.inserted.append(kw["action"])

    repo = _Repo()
    second = AuditLogger(audit_dir=tmp_path, audit_repo=repo)
    await second.restore()
    await second.record(action="AFTER_BOOT")

    rows = _rows(second)
    assert [r["action"] for r in rows] == ["IN_FILE", FOREIGN_WRITE_ACTION, "AFTER_BOOT"]
    assert rows[1]["prev_hash"] == tail
    assert rows[1]["payload"]["expected_prev_hash"] == "f" * 64
    assert second.verify_chain(max_entries=None) == (True, None)
    # Both rows reach the database too.
    assert repo.inserted == [FOREIGN_WRITE_ACTION, "AFTER_BOOT"]


@pytest.mark.asyncio
async def test_restore_matching_the_file_does_not_flag(tmp_path: Path):
    first = AuditLogger(audit_dir=tmp_path)
    await first.record(action="A")
    second = AuditLogger(audit_dir=tmp_path)
    await second.restore()  # walks the file
    await second.record(action="B")
    assert _actions(second) == ["A", "B"]


@pytest.mark.asyncio
async def test_alert_hook_sees_the_detection_and_the_real_entry(tmp_path: Path):
    a = AuditLogger(audit_dir=tmp_path)
    b = AuditLogger(audit_dir=tmp_path)
    await a.record(action="X")
    seen: list[str] = []
    b.alert_hook = lambda action, payload: seen.append(action)
    entry = await b.record(action="Y")
    assert seen == [FOREIGN_WRITE_ACTION, "Y"]
    assert entry.action == "Y"  # record() still returns the caller's entry


@pytest.mark.asyncio
async def test_truncated_last_line_skips_the_check(tmp_path: Path):
    """A half-written last line cannot be parsed; the logger must not guess."""
    a = AuditLogger(audit_dir=tmp_path)
    await a.record(action="A")
    with a._month_path().open("a", encoding="utf-8") as f:
        f.write('{"ts": "2026-09-10T14:00:00", "action": "PARTIAL"')
    b = AuditLogger(audit_dir=tmp_path)
    await b.record(action="B")
    assert FOREIGN_WRITE_ACTION not in a._month_path().read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_tail_read_handles_a_line_longer_than_one_chunk(tmp_path: Path):
    a = AuditLogger(audit_dir=tmp_path)
    await a.record(action="BIG", payload={"blob": "x" * 200_000})
    big_hash = _rows(a)[-1]["entry_hash"]
    assert AuditLogger._read_tail_hash(a._month_path()) == big_hash
    b = AuditLogger(audit_dir=tmp_path)
    await b.record(action="AFTER_BIG")
    rows = _rows(b)
    assert rows[1]["action"] == FOREIGN_WRITE_ACTION
    assert rows[1]["prev_hash"] == big_hash
    assert b.verify_chain(max_entries=None) == (True, None)


def test_detection_counts_as_a_health_warning():
    from app.api.health import _classify_audit_action

    assert _classify_audit_action(FOREIGN_WRITE_ACTION) == "warning"
