"""P.40 — Pure-Python unified-diff applier.

Applies a list of `HunkSpec` to disk after verifying:

1. Every `file_path` is in the writable allowlist (delegates to
   `file_reader.is_writable_path`).
2. Pre-image content matches the diff's `---` half exactly. Any
   drift between propose-time and apply-time → rollback + audit.
3. Total line count ≤ `max_total_lines` (default 500). Oversized
   patches refused.

Returns a typed `ApplyResult` describing what was applied + any
files that were skipped (with reasons).

Designed to be reversible: before any write, the original content
is captured in `_originals` so a single call to `revert(result)`
restores everything.

Implementation note: we don't shell out to `patch` or `git apply`
because they're platform-dependent and we want byte-exact behavior
controlled by Python. The applier handles standard unified-diff
hunks (`@@ -A,B +C,D @@`) and only the "context+add+remove" line
prefixes (` `, `+`, `-`); anything else triggers a refusal.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

from app.modules.support_agent.file_reader import (
    _project_root,
    is_writable_path,
)
from app.modules.support_agent.schema import HunkSpec

_HUNK_HEADER_RE = re.compile(
    r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@.*$"
)


# ---------------------------------------------------------------------------
# Result types


@dataclass(slots=True, frozen=True)
class FileApplyResult:
    path: str
    applied: bool
    reason: str  # "ok", "refused_not_writable", "pre_image_mismatch", "parse_error", "too_large"
    sha256_before: str | None = None
    sha256_after: str | None = None


@dataclass(slots=True)
class ApplyResult:
    files: list[FileApplyResult] = field(default_factory=list)
    rolled_back: bool = False
    # Originals captured for `revert()`. Map: rel_path -> original bytes
    # (None when the file didn't exist before — revert deletes it).
    originals: dict[str, bytes | None] = field(default_factory=dict)

    @property
    def all_applied(self) -> bool:
        return bool(self.files) and all(f.applied for f in self.files)

    @property
    def applied_count(self) -> int:
        return sum(1 for f in self.files if f.applied)


# ---------------------------------------------------------------------------
# Diff parsing


@dataclass(slots=True)
class _Hunk:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    lines: list[str]  # each starts with ' ', '+', or '-'


def _parse_unified_diff(diff: str) -> list[_Hunk] | None:
    """Parse a single-file unified diff into hunks. Returns None on
    malformed input. Headers (`---`/`+++`) are skipped — caller
    already binds to a specific `file_path`.
    """
    lines = diff.splitlines()
    hunks: list[_Hunk] = []
    i = 0
    n = len(lines)

    # Skip leading file headers
    while i < n and not lines[i].startswith("@@"):
        if lines[i].startswith(("--- ", "+++ ")) or lines[i].strip() == "":
            i += 1
        else:
            # tolerate Index:/diff --git lines
            if lines[i].startswith(("Index:", "diff --git", "old mode", "new mode")):
                i += 1
                continue
            return None

    while i < n:
        m = _HUNK_HEADER_RE.match(lines[i])
        if not m:
            return None
        old_start = int(m.group(1))
        old_count = int(m.group(2)) if m.group(2) else 1
        new_start = int(m.group(3))
        new_count = int(m.group(4)) if m.group(4) else 1
        i += 1

        body: list[str] = []
        while i < n and not lines[i].startswith("@@"):
            line = lines[i]
            if not line:
                # bare empty line in diff body counts as an empty context line
                body.append(" ")
            elif line[0] in (" ", "+", "-"):
                body.append(line)
            elif line.startswith("\\ No newline at end of file"):
                # silently accept the marker; we don't preserve newline-at-eof state
                pass
            else:
                return None
            i += 1
        hunks.append(_Hunk(old_start, old_count, new_start, new_count, body))

    return hunks if hunks else None


# ---------------------------------------------------------------------------
# Hunk application


def _apply_hunks(original: str, hunks: list[_Hunk]) -> tuple[str, bool, str]:
    """Apply hunks to `original` text. Returns `(new_text, ok, reason)`.

    Verifies pre-image: each hunk's removed/context lines must match
    the original at the specified position. Drift → reject with
    reason="pre_image_mismatch".
    """
    src_lines = original.splitlines(keepends=False)
    out: list[str] = []
    src_idx = 0  # 0-based index into src_lines

    for hunk in hunks:
        # Convert 1-based hunk header to 0-based index
        target_idx = max(hunk.old_start - 1, 0)
        # Copy unchanged source lines up to target_idx
        if target_idx > len(src_lines):
            return "", False, "pre_image_mismatch_overflow"
        if target_idx < src_idx:
            return "", False, "hunks_out_of_order"
        out.extend(src_lines[src_idx:target_idx])
        src_idx = target_idx

        for body_line in hunk.lines:
            tag = body_line[0] if body_line else " "
            content = body_line[1:] if body_line else ""
            if tag == " ":
                if src_idx >= len(src_lines):
                    return "", False, "pre_image_mismatch_eof"
                if src_lines[src_idx] != content:
                    return "", False, "pre_image_mismatch_context"
                out.append(src_lines[src_idx])
                src_idx += 1
            elif tag == "-":
                if src_idx >= len(src_lines):
                    return "", False, "pre_image_mismatch_eof_remove"
                if src_lines[src_idx] != content:
                    return "", False, "pre_image_mismatch_remove"
                src_idx += 1
            elif tag == "+":
                out.append(content)
            else:
                return "", False, f"bad_tag:{tag!r}"

    # Tail
    out.extend(src_lines[src_idx:])

    new_text = "\n".join(out)
    # Preserve a trailing newline iff the original had one
    if original.endswith("\n") and not new_text.endswith("\n"):
        new_text += "\n"
    return new_text, True, "ok"


# ---------------------------------------------------------------------------
# Public API


def apply(
    hunks: list[HunkSpec],
    *,
    max_total_lines: int = 500,
) -> ApplyResult:
    """Apply a list of HunkSpecs. Atomic: all-or-nothing per call.

    On any failure, files written so far are reverted from `originals`.
    """
    result = ApplyResult()

    # Pre-flight: total line cap
    total = sum(h.line_count for h in hunks)
    if total > max_total_lines:
        for h in hunks:
            result.files.append(FileApplyResult(
                path=h.file_path, applied=False, reason="too_large",
            ))
        return result

    # Pre-flight: writability allowlist
    for h in hunks:
        ok, reason = is_writable_path(h.file_path)
        if not ok:
            result.files.append(FileApplyResult(
                path=h.file_path, applied=False,
                reason=f"refused_not_writable:{reason}",
            ))
            return result  # early exit; nothing applied yet

    # Apply each hunk to disk
    root = _project_root()
    for h in hunks:
        target = (root / h.file_path).resolve()
        # Defense in depth — must be inside root
        try:
            target.relative_to(root)
        except ValueError:
            result.files.append(FileApplyResult(
                path=h.file_path, applied=False,
                reason="resolved_outside_root",
            ))
            _rollback(result)
            return result

        if target.exists() and target.is_file():
            try:
                original_bytes = target.read_bytes()
                original_text = original_bytes.decode("utf-8", errors="replace")
            except OSError as e:
                result.files.append(FileApplyResult(
                    path=h.file_path, applied=False, reason=f"read_error:{e}",
                ))
                _rollback(result)
                return result
            # P.72 — capture the revert baseline ONLY on the first hunk that
            # touches this file. When two hunks in one call target the same
            # path, the second read sees the FIRST hunk's already-written
            # content, so overwriting originals[path] here would persist a
            # half-applied intermediate as the "original" and break the
            # documented all-or-nothing rollback (revert would restore the
            # partial state, not the true pre-patch bytes).
            if h.file_path not in result.originals:
                result.originals[h.file_path] = original_bytes
        else:
            original_text = ""
            if h.file_path not in result.originals:
                result.originals[h.file_path] = None

        parsed = _parse_unified_diff(h.unified_diff)
        if parsed is None:
            result.files.append(FileApplyResult(
                path=h.file_path, applied=False, reason="parse_error",
            ))
            _rollback(result)
            return result

        new_text, ok, reason = _apply_hunks(original_text, parsed)
        if not ok:
            result.files.append(FileApplyResult(
                path=h.file_path, applied=False, reason=reason,
            ))
            _rollback(result)
            return result

        sha_before = (
            hashlib.sha256(original_text.encode("utf-8")).hexdigest()
            if original_text else None
        )
        sha_after = hashlib.sha256(new_text.encode("utf-8")).hexdigest()

        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(new_text, encoding="utf-8")
        except OSError as e:
            result.files.append(FileApplyResult(
                path=h.file_path, applied=False, reason=f"write_error:{e}",
            ))
            _rollback(result)
            return result

        result.files.append(FileApplyResult(
            path=h.file_path,
            applied=True,
            reason="ok",
            sha256_before=sha_before,
            sha256_after=sha_after,
        ))

    return result


def revert(result: ApplyResult) -> bool:
    """Restore files from `result.originals`. Returns True on full
    revert. After this, `result.rolled_back` is set. Idempotent.
    """
    if result.rolled_back:
        return True
    return _rollback(result)


def _rollback(result: ApplyResult) -> bool:
    root = _project_root()
    ok = True
    for rel_path, original_bytes in result.originals.items():
        target = (root / rel_path).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            ok = False
            continue
        try:
            if original_bytes is None:
                if target.exists():
                    target.unlink()
            else:
                target.write_bytes(original_bytes)
        except OSError:
            ok = False
    result.rolled_back = True
    return ok
