"""User-scoped data path resolution for TRA Trading.

When packaged as a desktop app (T1 distribution), the app must NOT write
to its install directory. All persistent state goes to the OS-defined
per-user data directory:

  Windows :  C:\\Users\\<name>\\AppData\\Local\\TRA\\TRA Trading
  macOS   :  ~/Library/Application Support/TRA Trading
  Linux   :  ~/.local/share/TRA Trading

Created on first call. Subdirectories:
  data/       — sqlite DB
  audit/      — hash-chained JSONL audit log
  backtest/   — parquet bar cache
  logs/       — rotating log files
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import UTC
from pathlib import Path

import platformdirs

APP_NAME = "TRA Trading"
APP_AUTHOR = "TRA"
APP_ID = "com.tra-trading.desktop"

# P.99 — deliberate opt-in to the per-user folder for a process the isolation
# guard would otherwise refuse: a container whose per-user folder already lives
# on its own volume, or a test that patches the platform default to tmp.
ALLOW_DEFAULT_DATA_DIR_ENV = "TRA_ALLOW_DEFAULT_DATA_DIR"


class DataDirIsolationError(RuntimeError):
    """P.99 — refused to fall back to the operator's real per-user folder.

    Raised when a process is clearly not the operator's app (it runs under
    pytest, or a source checkout points ``DATABASE_URL`` at a separate
    database) while ``TRA_DATA_DIR`` is unset. Such a process isolates only
    its database: the audit chain, reports, kill flags and logs would still
    resolve to the operator's real folder. On 2026-09-10 review probes did
    exactly that and forked the operator's September audit hash chain.
    """


def _running_under_pytest() -> bool:
    return "pytest" in sys.modules


def _is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def _platform_data_dir() -> Path:
    return Path(platformdirs.user_data_dir(APP_NAME, APP_AUTHOR))


def _points_at_platform_db(url: str) -> bool:
    """True when a SQLite ``DATABASE_URL`` names the per-user default DB."""
    for prefix in ("sqlite+aiosqlite:///", "sqlite:///"):
        if url.startswith(prefix):
            file_part = url[len(prefix):]
            break
    else:
        return False
    default = _platform_data_dir() / "data" / "trading.db"
    try:
        return os.path.normcase(os.path.abspath(file_part)) == os.path.normcase(
            os.path.abspath(str(default))
        )
    except (OSError, ValueError):
        return False


def check_data_dir_isolation() -> None:
    """P.99 — raise ``DataDirIsolationError`` when using the real per-user
    folder would be unsafe for this process.

    A no-op when ``TRA_DATA_DIR`` is set (the process is isolated) or when
    ``TRA_ALLOW_DEFAULT_DATA_DIR=1`` opts in. Otherwise it refuses:

      * any pytest process — backend/tests' conftest always sets
        ``TRA_DATA_DIR``, so this only trips for tests run from elsewhere
        (the 2026-09-10 probes lived in a scratch folder); and
      * a non-frozen process whose ``DATABASE_URL`` env names a database
        other than the per-user default.

    The installed app is frozen and never sets ``DATABASE_URL``, so it is
    never refused.
    """
    if os.environ.get("TRA_DATA_DIR", "").strip():
        return
    if os.environ.get(ALLOW_DEFAULT_DATA_DIR_ENV, "").strip() == "1":
        return
    if _running_under_pytest():
        raise DataDirIsolationError(
            "Refusing to use the real per-user data folder from a pytest "
            "process. Run tests from backend/tests (its conftest sets "
            "TRA_DATA_DIR) or set TRA_DATA_DIR to a scratch folder."
        )
    if _is_frozen():
        return
    db_env = os.environ.get("DATABASE_URL", "").strip()
    if db_env and not _points_at_platform_db(db_env):
        raise DataDirIsolationError(
            "DATABASE_URL points at a separate database but TRA_DATA_DIR is "
            "unset, so the audit log, reports, flags and logs would land in "
            "the real per-user folder. Set TRA_DATA_DIR to a scratch folder, "
            "or TRA_ALLOW_DEFAULT_DATA_DIR=1 to use the per-user folder on "
            "purpose."
        )


def redirected_state_env() -> list[str]:
    """P.105 C — the env vars pointing this process AWAY from the operator's
    own per-user state, most-total first.

    ``TRA_DATA_DIR`` redirects everything (database, flag files, audit,
    reports). ``DATABASE_URL`` redirects only the database, so a process can
    read a virgin `live_trading_enabled` / `live_key_verified` while the arm
    and kill flags still resolve to the real folder — a half-detached state
    that renders as "you never enabled LIVE".

    A ``DATABASE_URL`` naming the per-user default DB is not a redirect.
    """
    out: list[str] = []
    if os.environ.get("TRA_DATA_DIR", "").strip():
        out.append("TRA_DATA_DIR")
    db_env = os.environ.get("DATABASE_URL", "").strip()
    if db_env and not _points_at_platform_db(db_env):
        out.append("DATABASE_URL")
    return out


def state_redirect_note() -> str | None:
    """P.105 C — the operator-facing warning for a FROZEN build reading
    redirected state, else ``None``.

    Frozen only, deliberately: the installed app never sets either variable,
    so any value is an override someone applied on purpose (a launch-verify,
    a cloud deploy, a stray shell export). Source checkouts and tests set
    them constantly and are not the audience.

    The P.99 isolation guard would refuse ``DATABASE_URL`` — but it returns
    early for a frozen build, so the installed app accepts the redirect
    SILENTLY and then presents the resulting virgin gates as the truth. This
    note is what stops that reading as "LIVE turned itself off".
    """
    if not _is_frozen():
        return None
    names = redirected_state_env()
    if not names:
        return None
    what = (
        "all app state (database, flags, audit, reports)"
        if "TRA_DATA_DIR" in names
        else "the database (settings, LIVE toggle, key verification)"
    )
    verb = "is set" if len(names) == 1 else "are set"
    unset = "Unset it" if len(names) == 1 else "Unset them"
    return (
        f"Running against redirected state — {' and '.join(names)} {verb}, so "
        f"{what} is being read from somewhere other than this machine's "
        "normal location. Settings you saved earlier, including the LIVE "
        f"toggle, are not being read. {unset} and relaunch to use them."
    )


def user_data_dir() -> Path:
    """Top-level per-user app data directory. Created if missing.

    P.79 — honors a ``TRA_DATA_DIR`` env override so a launch-verify / test
    instance can fully isolate ALL app state (audit chain, reports, kill
    flags, backtest cache, `.onboarded`) into a scratch dir — not just the
    SQLite DB (``DATABASE_URL`` only redirects the DB). Without this, a
    scratch instance wrote its boot audit rows into the OPERATOR'S real
    ``audit/`` dir, breaking their hash-chain. Unset → the OS-defined
    per-user dir, after the P.99 isolation guard."""
    override = os.environ.get("TRA_DATA_DIR", "").strip()
    if override:
        p = Path(override)
    else:
        check_data_dir_isolation()
        p = _platform_data_dir()
    p.mkdir(parents=True, exist_ok=True)
    return p


def user_log_dir() -> Path:
    # P.79 — same isolation seam: keep logs beside the isolated data dir so a
    # scratch instance never appends to the operator's real log files either.
    override = os.environ.get("TRA_DATA_DIR", "").strip()
    if override:
        p = Path(override) / "logs"
    else:
        check_data_dir_isolation()
        p = Path(platformdirs.user_log_dir(APP_NAME, APP_AUTHOR))
    p.mkdir(parents=True, exist_ok=True)
    return p


def db_path() -> Path:
    p = user_data_dir() / "data"
    p.mkdir(parents=True, exist_ok=True)
    return p / "trading.db"


def database_url() -> str:
    """SQLite URL for aiosqlite using the resolved per-user DB path."""
    return f"sqlite+aiosqlite:///{db_path().as_posix()}"


def audit_dir() -> Path:
    p = user_data_dir() / "audit"
    p.mkdir(parents=True, exist_ok=True)
    return p


def backtest_cache_dir() -> Path:
    p = user_data_dir() / "backtest"
    p.mkdir(parents=True, exist_ok=True)
    return p


def bar_cache_dir() -> Path:
    p = backtest_cache_dir() / "bars"
    p.mkdir(parents=True, exist_ok=True)
    return p


def universe_cache_dir() -> Path:
    p = user_data_dir() / "universe"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _candidate_desktop_dirs() -> list[Path]:
    """Best-effort list of Desktop-like locations, most-preferred first.

    Windows Desktop is frequently redirected into OneDrive, so we probe
    both the classic `~/Desktop` and `~/OneDrive/Desktop`. Falls through
    to Documents and finally the app data dir so the resolver NEVER
    returns a path it can't create.
    """
    home = Path.home()
    out: list[Path] = []
    # Classic + OneDrive-redirected Desktop.
    out.append(home / "Desktop")
    onedrive = os.environ.get("OneDrive") or os.environ.get("OneDriveConsumer")
    if onedrive:
        out.append(Path(onedrive) / "Desktop")
    out.append(home / "OneDrive" / "Desktop")
    # Documents fallbacks.
    out.append(home / "Documents")
    onedrive_docs = onedrive
    if onedrive_docs:
        out.append(Path(onedrive_docs) / "Documents")
    return out


def reports_output_dir(override: str | None = None) -> Path:
    """P.48 — resolve the operator-facing folder where report FILES land.

    Resolution order:
      1. `override` (from `settings.reports_output_dir`) if non-empty.
      2. The first existing Desktop-like directory (classic or OneDrive),
         under which we create `TRA Trading Reports/`.
      3. `~/Documents/TRA Trading Reports/` if no Desktop exists.
      4. `<user_data_dir>/reports/` as a guaranteed-writable last resort.

    The chosen directory (and per-cadence subdirs) are created on call.
    Designed to be EASILY ACCESSIBLE — the operator double-clicks an
    HTML report straight off their Desktop.

    P.83 — the ``TRA_DATA_DIR`` isolation seam wins over EVERYTHING,
    including the settings override: a launch-verify / test instance may
    load the same settings file as the operator, and on 2026-07-20 a
    scratch instance with an EMPTY database overwrote all six of the
    operator's real Desktop report files with zero-data versions because
    this resolver was the one path the isolation never covered.
    """
    if os.environ.get("TRA_DATA_DIR", "").strip():
        p = user_data_dir() / "reports"
        p.mkdir(parents=True, exist_ok=True)
        return p
    # P.99 — the same scratch process must not reach the operator's Desktop
    # folder either (raises for it; a no-op for the real app).
    check_data_dir_isolation()
    folder_name = "TRA Trading Reports"
    if override and override.strip():
        p = Path(override.strip())
        try:
            p.mkdir(parents=True, exist_ok=True)
            return p
        except Exception:
            pass  # fall through to auto-resolution
    for base in _candidate_desktop_dirs():
        try:
            if base.exists():
                p = base / folder_name
                p.mkdir(parents=True, exist_ok=True)
                return p
        except Exception:
            continue
    # Guaranteed-writable fallback.
    p = user_data_dir() / "reports"
    p.mkdir(parents=True, exist_ok=True)
    return p


def kill_flag_path() -> Path:
    """Live-trading kill flag — checked by LiveTradingLock."""
    return user_data_dir() / "live_trading_kill.flag"


def quiz_completed_path() -> Path:
    return user_data_dir() / "live_trading_quiz_completed.txt"


def unlock_flag_path() -> Path:
    return user_data_dir() / "live_trading_unlocked.flag"


def installer_shutdown_marker_path() -> Path:
    """P.97 — one-shot marker the Inno installer writes just before it
    stops a running instance (graceful-shutdown POST, then taskkill)."""
    return user_data_dir() / ".installer_shutdown"


def consume_installer_shutdown_marker(max_age_s: float = 86400.0) -> bool:
    """P.97 — True when the previous run was stopped by the installer.

    The installer's taskkill fallback ends the process before the lifespan
    teardown can persist ``clean_shutdown = True``, so the next boot read
    every upgrade as a crash and fired the CRITICAL
    ``PROCESS_RESTART_UNEXPECTED`` alert + incident (observed live on the
    p49.4 upgrade, 2026-09-01). The marker lets that boot tell "the
    operator ran an installer" apart from "the process died unattended".

    One-shot by construction: the marker is DELETED on every call that
    finds it — clean boots included — so it can never linger and mask a
    later, genuine crash. A marker older than ``max_age_s`` (24h) is
    deleted but NOT honored: it can only exist if an installer wrote it
    and then never killed the app (aborted mid-run), and honoring it days
    later could downgrade a real crash. If the delete itself fails we also
    refuse to honor it — returning True twice for one install must be
    impossible.
    """
    p = installer_shutdown_marker_path()
    try:
        st = p.stat()
    except OSError:
        return False  # absent — the normal case
    fresh = (time.time() - st.st_mtime) <= max_age_s
    try:
        p.unlink()
    except OSError:
        return False
    return fresh


def os_session_end_marker_path() -> Path:
    """P.99 INC-4 — marker app/win_session.py writes when Windows ends the
    session (shutdown, restart, sign-out, update restart) while the app runs."""
    return user_data_dir() / ".os_session_end"


def write_os_session_end_marker(*, pid: int, lparam_flags: int, at: str) -> None:
    """Write the session-end marker and fsync it: Windows terminates the
    process moments later. Raises on failure; the caller logs it."""
    p = os_session_end_marker_path()
    tmp = p.with_name(p.name + ".tmp")
    record = {"pid": int(pid), "at": str(at), "lparam_flags": int(lparam_flags)}
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(json.dumps(record))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, p)


def consume_os_session_end_marker(prev_pid: int | None) -> dict | None:
    """P.99 INC-4 — the marker's record when Windows ended the PREVIOUS run's
    session, else None.

    Deleted on every call that finds it, clean boots included (like the
    installer marker). Honoured only when its pid is the previous run's pid,
    which the boot probe persists, so a marker from an older run can never
    downgrade a later crash. No age limit: a machine can stay switched off for
    days after an orderly shutdown. A failed delete refuses, so one marker can
    never downgrade two boots."""
    p = os_session_end_marker_path()
    try:
        raw = p.read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        p.unlink()
    except OSError:
        return None
    try:
        record = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(record, dict) or prev_pid is None:
        return None
    try:
        if int(record.get("pid")) != int(prev_pid):
            return None
    except (TypeError, ValueError):
        return None
    return record


def first_run_marker_path() -> Path:
    """Existence indicates the user has completed onboarding."""
    return user_data_dir() / ".onboarded"


def is_first_run() -> bool:
    return not first_run_marker_path().exists()


def mark_onboarded() -> None:
    from datetime import datetime
    p = first_run_marker_path()
    p.write_text(datetime.now(UTC).isoformat())
