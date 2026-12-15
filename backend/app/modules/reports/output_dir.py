"""P.83 — deterministic, persisted report-folder resolution.

`paths.reports_output_dir()` re-resolves the Desktop chain on EVERY
write, keyed on the live `$OneDrive` env var — so a OneDrive redirection
appearing/disappearing silently moved the operator's reports to a
different folder. This wrapper persists the first successful resolution
in engine_state and reuses it while it stays writable, so the folder can
only move when the old one is genuinely gone (and the move is audited).

Resolution order:
  1. ``TRA_DATA_DIR`` isolation → ``<user_data_dir>/reports`` — never
     persisted (a scratch instance owns its own engine_state anyway, and
     the real instance's persisted value must never be poisoned by one).
  2. `settings.reports_output_dir` override (operator's explicit choice).
  3. The PERSISTED prior resolution, reused while still writable.
  4. Fresh `paths.reports_output_dir()` Desktop-chain resolution,
     then persisted + audited (`REPORTS_FOLDER_RESOLVED`).
"""
from __future__ import annotations

import os
import uuid
from pathlib import Path
from typing import Any

import structlog

from app import paths

log = structlog.get_logger("reports.output_dir")

_STATE_KEY = "reports_output_dir_resolved"


def _is_writable(p: Path) -> bool:
    """mkdir -p then create+delete a probe file; False on any OSError."""
    try:
        p.mkdir(parents=True, exist_ok=True)
        probe = p / f".tra-write-probe-{uuid.uuid4().hex[:8]}"
        probe.write_text("probe", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


async def resolve_reports_root(
    engine_state_repo: Any,
    *,
    settings_override: str | None = None,
    audit_logger: Any | None = None,
) -> Path:
    """Resolve the report output root per the module docstring. The real
    app never gets an exception here — the underlying resolver has a
    guaranteed-writable fallback. P.99: an unisolated scratch process gets
    ``paths.DataDirIsolationError`` instead of the operator's folder."""
    # (1) Isolation beats everything (see paths.reports_output_dir P.83).
    if os.environ.get("TRA_DATA_DIR", "").strip():
        return paths.reports_output_dir()

    # P.99 — an unisolated scratch process must not reach the operator's
    # folder through the persisted path in (3) either: a scratch copy of the
    # operator's database carries that path. Raises for such a process; a
    # no-op for the real app.
    paths.check_data_dir_isolation()

    # (2) Operator's explicit override.
    if settings_override and settings_override.strip():
        return paths.reports_output_dir(settings_override)

    # (3) Persisted prior resolution, while writable.
    persisted: str | None = None
    if engine_state_repo is not None:
        try:
            persisted = await engine_state_repo.get(_STATE_KEY)
        except Exception as e:  # pragma: no cover — defensive
            log.warning("reports.resolved_dir_read_failed", err=str(e))
    if isinstance(persisted, str) and persisted.strip():
        p = Path(persisted)
        if _is_writable(p):
            return p
        log.warning(
            "reports.resolved_dir_stale", persisted=persisted,
        )

    # (4) Fresh resolution → persist + audit so the choice is visible
    # and stable across OneDrive env flapping.
    p = paths.reports_output_dir()
    if engine_state_repo is not None:
        try:
            await engine_state_repo.set(_STATE_KEY, str(p))
        except Exception as e:  # pragma: no cover — defensive
            log.warning("reports.resolved_dir_persist_failed", err=str(e))
    if audit_logger is not None:
        try:
            await audit_logger.record(
                action="REPORTS_FOLDER_RESOLVED",
                user="system",
                payload={"path": str(p), "prior": persisted},
            )
        except Exception:  # pragma: no cover — best-effort
            pass
    log.info("reports.folder_resolved", path=str(p), prior=persisted)
    return p
