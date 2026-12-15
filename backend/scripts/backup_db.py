"""Local snapshot of `data/trading.db` to `data/backups/` with rolling
14-day retention.

Per plan §11.1: optional 18:00 ET cron during paper phase. Replaced by
S3 hourly backup once cloud-deployed (Step 58).

P.41.E E12 — `run_backup()` exposed as a callable so the lifespan
periodic loop can import + invoke without subprocess overhead.
"""
from __future__ import annotations
import shutil
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SRC = ROOT / "data" / "trading.db"
DEFAULT_DEST_DIR = ROOT / "data" / "backups"
RETENTION_DAYS = 14
MIN_INTERVAL_HOURS = 23  # idempotency: skip if last backup < N hours old


@dataclass(slots=True, frozen=True)
class BackupResult:
    success: bool
    skipped_reason: str | None = None
    dest_path: str | None = None
    pruned_count: int = 0
    bytes_written: int = 0
    # P.90 B7 — how the snapshot was taken: "vacuum" (complete, includes
    # WAL) or "copy" (fallback; main file + -wal sibling copied).
    method: str = "vacuum"


def _snapshot_db(src: Path, dest: Path) -> str:
    """P.90 B7 — atomic full-state snapshot via ``VACUUM INTO``.

    A plain file copy MISSES everything still sitting in the ``-wal``
    file (observed on the operator's box: 4.1MB of WAL against a 4.3MB
    main file — roughly half the state absent from every backup).
    ``VACUUM INTO`` serializes the COMPLETE current database (main +
    WAL) into a fresh single file without blocking writers.

    Fallback on any failure: copy the main file AND its ``-wal``
    sibling with matching names, so opening the backup replays the WAL.
    Returns the method used ("vacuum" | "copy").
    """
    import sqlite3

    try:
        con = sqlite3.connect(str(src), timeout=30.0)
        try:
            con.execute("VACUUM INTO ?", (str(dest),))
        finally:
            con.close()
        return "vacuum"
    except Exception:
        shutil.copy2(src, dest)
        wal = Path(str(src) + "-wal")
        if wal.exists():
            shutil.copy2(wal, Path(str(dest) + "-wal"))
        return "copy"


def _last_backup_age_hours(dest_dir: Path) -> float | None:
    """Return age in hours of the newest backup file, or None if no
    backups exist yet."""
    try:
        backups = list(dest_dir.glob("trading-*.db"))
    except FileNotFoundError:
        return None
    if not backups:
        return None
    newest_mtime = max(p.stat().st_mtime for p in backups)
    age = datetime.now(timezone.utc).timestamp() - newest_mtime
    return age / 3600.0


def run_backup(
    *,
    src: Path | None = None,
    dest_dir: Path | None = None,
    retention_days: int = RETENTION_DAYS,
    min_interval_hours: float = MIN_INTERVAL_HOURS,
    force: bool = False,
) -> BackupResult:
    """Perform one backup cycle: copy + prune. Idempotent — by default
    skips when last backup < `min_interval_hours` old.

    Importable from `lifespan.py` for the periodic backup loop.
    """
    # P.58 — resolve the LIVE per-user DB, not the dev-relative
    # `parents[2]/data/trading.db`. In the frozen exe `__file__` lives in
    # the _MEI temp dir, so DEFAULT_SRC pointed at a non-existent path →
    # every backup cycle returned `source_missing` and no backup ran.
    if src is None:
        try:
            from app.paths import db_path

            resolved = db_path()
            src = resolved if resolved.exists() else DEFAULT_SRC
        except Exception:
            src = DEFAULT_SRC
    if dest_dir is None:
        # Keep backups next to the live DB (per-user data dir) when we
        # resolved it there; else the dev default.
        dest_dir = (
            src.parent / "backups" if src != DEFAULT_SRC else DEFAULT_DEST_DIR
        )
    if not src.exists():
        return BackupResult(success=False, skipped_reason="source_missing")
    dest_dir.mkdir(parents=True, exist_ok=True)
    if not force:
        age = _last_backup_age_hours(dest_dir)
        if age is not None and age < min_interval_hours:
            return BackupResult(
                success=True,
                skipped_reason=f"last_backup_{age:.1f}h_old",
            )
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    dest = dest_dir / f"trading-{ts}.db"
    method = _snapshot_db(src, dest)
    bytes_written = dest.stat().st_size
    # Prune older than retention (incl. any -wal sibling a fallback copy
    # left next to its snapshot).
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    pruned = 0
    for p in dest_dir.glob("trading-*.db"):
        try:
            mtime = datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc)
            if mtime < cutoff:
                p.unlink()
                sibling = Path(str(p) + "-wal")
                if sibling.exists():
                    sibling.unlink()
                pruned += 1
        except Exception:
            continue
    return BackupResult(
        success=True,
        dest_path=str(dest),
        pruned_count=pruned,
        bytes_written=bytes_written,
        method=method,
    )


def main() -> int:
    result = run_backup(force=True)
    if not result.success:
        print(f"[ERROR] {result.skipped_reason}", file=sys.stderr)
        return 1
    if result.dest_path:
        print(f"[OK] backed up to {result.dest_path} ({result.bytes_written} bytes)")
    if result.pruned_count:
        print(f"[OK] pruned {result.pruned_count} old backups (> {RETENTION_DAYS} days)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
