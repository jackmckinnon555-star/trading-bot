"""AuditLogger — hash-chained audit log.

Per plan Step 51:
  Every state-changing live action writes to:
    1. `audit_log` table (DB row, queryable)
    2. `data/audit/YYYY-MM.jsonl` (append-only file, off-DB durability)

Each entry includes a SHA-256 hash chain:
    hash_n = sha256( canonical_json(payload_n) + previous_hash )

`verify_chain()` walks the file/table and returns:
    (True, None) on a clean chain
    (False, "entry N hash mismatch") on tamper detection

Compliance posture: SEC Rule 17a-4 mandates 5-year retention. Step 58
mirrors the JSONL files to S3 with cross-region replication.
"""
from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import structlog

log = structlog.get_logger("audit")
AUDIT_DIR = Path("data/audit")
GENESIS_HASH = "0" * 64
# P.99 — written when the file's last entry was appended by someone else.
FOREIGN_WRITE_ACTION = "AUDIT_CHAIN_FOREIGN_WRITE_DETECTED"
_TAIL_READ_CHUNK = 65536


def _canonical(payload: dict[str, Any]) -> str:
    """Stable JSON encoding (sorted keys, no whitespace)."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def hash_entry(payload: dict[str, Any], prev_hash: str) -> str:
    return hashlib.sha256((_canonical(payload) + prev_hash).encode("utf-8")).hexdigest()


@dataclass(slots=True)
class AuditEntry:
    ts: str
    action: str
    user: str
    payload: dict[str, Any]
    prev_hash: str
    entry_hash: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "ts": self.ts,
            "action": self.action,
            "user": self.user,
            "payload": self.payload,
            "prev_hash": self.prev_hash,
            "entry_hash": self.entry_hash,
        }


class AuditLogger:
    def __init__(self, *, audit_dir: Path = AUDIT_DIR, audit_repo=None):
        self.audit_dir = audit_dir
        self.audit_repo = audit_repo
        self._last_hash: str = GENESIS_HASH
        # P.99 — (file, entry_hash) of the last line THIS logger wrote. It lags
        # `_last_hash` only after our own failed file write, which must not be
        # reported as another process's write.
        self._file_tail_ours: tuple[Path, str] | None = None
        self.audit_dir.mkdir(parents=True, exist_ok=True)
        # P.90 B9 — optional alert fan-out, assigned by lifespan:
        # `async def hook(action, payload)`. The audit log is the single
        # choke point EVERY critical event already passes through, so
        # hooking here means no per-call-site alert wiring can be missed.
        # Invoked AFTER the durable write; a hook failure never breaks
        # (or un-persists) the audit trail.
        self.alert_hook = None

    async def restore(self) -> None:
        """Load the most recent hash from disk (or DB if available)."""
        if self.audit_repo is not None:
            try:
                last = await self.audit_repo.last_entry()
                if last:
                    h = last.get("entry_hash")
                    if isinstance(h, str) and h:
                        self._last_hash = h
                        return
            except Exception as e:
                log.warning("audit.restore_db_err", err=str(e))

        # Fallback: walk current month's file.
        path = self._month_path()
        if path.exists():
            try:
                with path.open("r") as f:
                    for line in f:
                        if not line.strip():
                            continue
                        try:
                            entry = json.loads(line)
                            self._last_hash = entry.get("entry_hash", self._last_hash)
                        except Exception:
                            continue
            except Exception as e:
                log.warning("audit.restore_file_err", err=str(e))

    async def record(
        self,
        *,
        action: str,
        user: str = "system",
        payload: dict[str, Any] | None = None,
    ) -> AuditEntry:
        path = self._month_path()
        pending: list[AuditEntry] = []

        # P.99 — foreign-writer check. The file's last entry should be the one
        # this logger chains from (`_last_hash`). When it is not, and it is
        # also not the last line THIS logger wrote, another process appended
        # to the file — review probes did on 2026-09-10 and forked the chain
        # without a trace. Record that first, chained from the file's real
        # tail, so the file stays verifiable and the break is visible.
        # Everything up to the DB writes below is synchronous, so a concurrent
        # record() in this process cannot interleave between the check and
        # the appends.
        found = self._read_tail_hash(path)
        ours = (
            self._file_tail_ours[1]
            if self._file_tail_ours is not None and self._file_tail_ours[0] == path
            else None
        )
        if found is not None and found != self._last_hash and found != ours:
            log.warning(
                "audit.foreign_write_detected",
                file=path.name,
                expected_prev_hash=self._last_hash,
                found_file_tail_hash=found,
            )
            pending.append(
                self._append(
                    path,
                    action=FOREIGN_WRITE_ACTION,
                    user="system",
                    payload={
                        "file": path.name,
                        "expected_prev_hash": self._last_hash,
                        "found_file_tail_hash": found,
                        "note": (
                            "The audit file's last entry was not written by "
                            "this app process: another program wrote to the "
                            "file, or an earlier write to it failed. This row "
                            "links the chain to the file's actual last entry "
                            "so the file still verifies."
                        ),
                    },
                    prev_hash=found,
                )
            )

        entry = self._append(
            path,
            action=action,
            user=user,
            payload=payload or {},
            prev_hash=self._last_hash,
        )
        pending.append(entry)

        # 2. DB rows.
        for e in pending:
            await self._persist_db(e)

        # 3. P.90 B9 — best-effort alert fan-out (after the durable write).
        for e in pending:
            await self._fire_alert_hook(e)

        return entry

    def _append(
        self,
        path: Path,
        *,
        action: str,
        user: str,
        payload: dict[str, Any],
        prev_hash: str,
    ) -> AuditEntry:
        """Build the next chained entry, append it to ``path`` and advance
        ``_last_hash``. A failed file write is logged, never raised."""
        ts = datetime.now(UTC).isoformat()
        body = {
            "ts": ts,
            "action": action,
            "user": user,
            "payload": payload,
            "prev_hash": prev_hash,
        }
        entry_hash = hash_entry(body, prev_hash)
        entry = AuditEntry(
            ts=ts,
            action=action,
            user=user,
            payload=payload,
            prev_hash=prev_hash,
            entry_hash=entry_hash,
        )
        # 1. JSONL file (durable + offline-readable).
        # P.43.A1 — flush + fsync before the handle closes. A plain
        # `with open(...)` flushes Python's buffer on close but does
        # NOT force the OS page cache to disk; a power loss or hard
        # crash in that window can lose or truncate the last
        # compliance row. `os.fsync` makes the append durable. Audit
        # rows are low-frequency governance events, so the per-row
        # fsync cost (sub-millisecond on SSD) is well worth it.
        try:
            self._write_line(path, _canonical(entry.to_dict()) + "\n")
            self._file_tail_ours = (path, entry_hash)
        except Exception as e:
            log.error("audit.file_write_err", err=str(e))
        self._last_hash = entry_hash
        return entry

    def _write_line(self, path: Path, line: str) -> None:
        with path.open("a") as f:
            f.write(line)
            f.flush()
            os.fsync(f.fileno())

    async def _persist_db(self, entry: AuditEntry) -> None:
        if self.audit_repo is None:
            return
        try:
            await self.audit_repo.insert(
                action=entry.action,
                user=entry.user,
                payload_json={
                    "payload": entry.payload,
                    "prev_hash": entry.prev_hash,
                    "entry_hash": entry.entry_hash,
                },
            )
        except Exception as e:
            log.warning("audit.db_write_err", err=str(e))

    async def _fire_alert_hook(self, entry: AuditEntry) -> None:
        if self.alert_hook is None:
            return
        try:
            res = self.alert_hook(entry.action, entry.payload)
            if hasattr(res, "__await__"):
                await res
        except Exception as e:
            log.warning("audit.alert_hook_err", err=str(e))

    @staticmethod
    def _read_tail_hash(path: Path) -> str | None:
        """``entry_hash`` of the last complete line of ``path``.

        None when the file is missing or empty, or its last line cannot be
        parsed (a truncated write) — the caller then skips the foreign-writer
        check rather than guessing. Reads backwards in chunks, so a month-long
        file costs one short read."""
        try:
            with path.open("rb") as f:
                f.seek(0, os.SEEK_END)
                pos = f.tell()
                buf = b""
                while pos > 0:
                    step = min(_TAIL_READ_CHUNK, pos)
                    pos -= step
                    f.seek(pos)
                    buf = f.read(step) + buf
                    if b"\n" in buf.rstrip(b"\r\n"):
                        break
            last = buf.rstrip(b"\r\n").rsplit(b"\n", 1)[-1].strip()
            if not last:
                return None
            entry = json.loads(last.decode("utf-8"))
        except Exception:
            return None
        h = entry.get("entry_hash") if isinstance(entry, dict) else None
        return h if isinstance(h, str) and h else None

    def _month_path(self) -> Path:
        n = datetime.now(UTC)
        return self.audit_dir / f"{n.strftime('%Y-%m')}.jsonl"

    # P.41.G G8 — soft cap so /api/audit/verify-chain doesn't hang on
    # ~12k-entry month-long chains during routine operator use. Pass
    # `max_entries=None` (or set ?full=1 on the endpoint) when the
    # operator explicitly asks for a full year-end verify.
    DEFAULT_VERIFY_MAX_ENTRIES = 5000

    def verify_chain(
        self,
        file_path: Path | None = None,
        *,
        max_entries: int | None = DEFAULT_VERIFY_MAX_ENTRIES,
    ) -> tuple[bool, str | None]:
        path = file_path or self._month_path()
        if not path.exists():
            return True, None
        prev = GENESIS_HASH
        n = 0
        first = True
        with path.open("r") as f:
            for line in f:
                if not line.strip():
                    continue
                n += 1
                if max_entries is not None and n > max_entries:
                    # Stop after the cap — chain through `n` is verified.
                    # Caller can opt into a full pass with max_entries=None.
                    return True, None
                try:
                    entry = json.loads(line)
                except Exception as e:
                    return False, f"entry {n} parse error: {e}"
                # P.79 R16 — restore() chains `_last_hash` CONTINUOUSLY across
                # month files (data/audit/YYYY-MM.jsonl), so a non-first month's
                # first entry's prev_hash is the PRIOR month's last entry_hash,
                # NOT GENESIS. Seeding prev=GENESIS made verify_chain falsely
                # return "entry 1 prev_hash mismatch" on every month after the
                # first on a long-running instance. Seed prev from the first
                # entry's OWN prev_hash so we verify intra-file integrity (each
                # entry follows from the last + its recorded link) without
                # asserting the file begins at GENESIS. For the first-ever month
                # the first prev_hash IS GENESIS, so this is no weaker there.
                if first:
                    prev = entry.get("prev_hash", GENESIS_HASH)
                    first = False
                if entry.get("prev_hash") != prev:
                    return False, f"entry {n} prev_hash mismatch"
                payload_for_hash = {
                    "ts": entry["ts"],
                    "action": entry["action"],
                    "user": entry["user"],
                    "payload": entry["payload"],
                    "prev_hash": entry["prev_hash"],
                }
                expected = hash_entry(payload_for_hash, prev)
                if expected != entry.get("entry_hash"):
                    return False, f"entry {n} hash mismatch"
                prev = entry["entry_hash"]
        return True, None

    @classmethod
    def verify_chain_lines(cls, lines: Iterable[str]) -> tuple[bool, str | None]:
        """Test helper — verify a chain from in-memory iterable."""
        prev = GENESIS_HASH
        n = 0
        for line in lines:
            if not line.strip():
                continue
            n += 1
            try:
                entry = json.loads(line)
            except Exception as e:
                return False, f"entry {n} parse error: {e}"
            if entry.get("prev_hash") != prev:
                return False, f"entry {n} prev_hash mismatch"
            payload_for_hash = {
                "ts": entry["ts"],
                "action": entry["action"],
                "user": entry["user"],
                "payload": entry["payload"],
                "prev_hash": entry["prev_hash"],
            }
            expected = hash_entry(payload_for_hash, prev)
            if expected != entry.get("entry_hash"):
                return False, f"entry {n} hash mismatch"
            prev = entry["entry_hash"]
        return True, None
