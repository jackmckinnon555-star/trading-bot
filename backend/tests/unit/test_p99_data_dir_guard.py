"""P.99 — data-dir isolation guard.

On 2026-09-10 review probes booted the full app from a scratch folder with
only DATABASE_URL isolated. They ran outside backend/tests, so no conftest
pinned TRA_DATA_DIR, and `paths.audit_dir()` resolved to the operator's real
folder: three boots appended rows to the operator's September audit file and
forked its hash chain. The guard turns that configuration into a loud error.
"""
from __future__ import annotations

from pathlib import Path

import platformdirs
import pytest

from app import paths


@pytest.fixture
def unisolated(monkeypatch, tmp_path: Path) -> Path:
    """TRA_DATA_DIR, the opt-in and DATABASE_URL all unset; the platform
    default folders point at tmp so nothing here can touch the real machine."""
    monkeypatch.setattr(
        platformdirs, "user_data_dir",
        lambda *a, **k: str(tmp_path / "platform-data"),
    )
    monkeypatch.setattr(
        platformdirs, "user_log_dir",
        lambda *a, **k: str(tmp_path / "platform-logs"),
    )
    monkeypatch.delenv("TRA_DATA_DIR", raising=False)
    monkeypatch.delenv("TRA_ALLOW_DEFAULT_DATA_DIR", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    return tmp_path


def _not_pytest(monkeypatch, *, frozen: bool) -> None:
    monkeypatch.setattr(paths, "_running_under_pytest", lambda: False)
    monkeypatch.setattr(paths, "_is_frozen", lambda: frozen)


def test_pytest_process_without_tra_data_dir_is_refused(unisolated):
    with pytest.raises(paths.DataDirIsolationError, match="TRA_DATA_DIR"):
        paths.user_data_dir()
    with pytest.raises(paths.DataDirIsolationError):
        paths.audit_dir()
    with pytest.raises(paths.DataDirIsolationError):
        paths.user_log_dir()
    with pytest.raises(paths.DataDirIsolationError):
        paths.reports_output_dir()
    with pytest.raises(paths.DataDirIsolationError):
        paths.reports_output_dir(str(unisolated / "override"))
    assert not (unisolated / "platform-data").exists()
    assert not (unisolated / "override").exists()


def test_database_url_only_is_refused_for_a_source_run(unisolated, monkeypatch):
    """The exact probe configuration, minus pytest: a scratch database with
    the data folder left at the default."""
    _not_pytest(monkeypatch, frozen=False)
    monkeypatch.setenv(
        "DATABASE_URL", f"sqlite+aiosqlite:///{(unisolated / 'scratch.db').as_posix()}"
    )
    with pytest.raises(paths.DataDirIsolationError, match="DATABASE_URL"):
        paths.audit_dir()
    assert not (unisolated / "platform-data").exists()


def test_source_run_without_database_url_uses_the_default(unisolated, monkeypatch):
    _not_pytest(monkeypatch, frozen=False)
    assert paths.user_data_dir() == unisolated / "platform-data"
    assert paths.user_log_dir() == unisolated / "platform-logs"


def test_source_run_on_the_default_database_is_allowed(unisolated, monkeypatch):
    _not_pytest(monkeypatch, frozen=False)
    default_db = unisolated / "platform-data" / "data" / "trading.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{default_db.as_posix()}")
    assert paths.audit_dir() == unisolated / "platform-data" / "audit"


def test_installed_app_is_never_refused(unisolated, monkeypatch):
    """The frozen app never sets DATABASE_URL; even if something did, the
    guard must not stop the operator's app from booting."""
    _not_pytest(monkeypatch, frozen=True)
    monkeypatch.setenv(
        "DATABASE_URL", f"sqlite+aiosqlite:///{(unisolated / 'x.db').as_posix()}"
    )
    assert paths.user_data_dir() == unisolated / "platform-data"


def test_tra_data_dir_always_wins(unisolated, monkeypatch):
    scratch = unisolated / "scratch"
    monkeypatch.setenv("TRA_DATA_DIR", str(scratch))
    monkeypatch.setenv(
        "DATABASE_URL", f"sqlite+aiosqlite:///{(unisolated / 'x.db').as_posix()}"
    )
    assert paths.audit_dir() == scratch / "audit"
    assert paths.user_log_dir() == scratch / "logs"
    assert paths.reports_output_dir() == scratch / "reports"


def test_opt_in_allows_the_default_on_purpose(unisolated, monkeypatch):
    monkeypatch.setenv("TRA_ALLOW_DEFAULT_DATA_DIR", "1")
    assert paths.user_data_dir() == unisolated / "platform-data"


def test_opt_in_needs_the_exact_value(unisolated, monkeypatch):
    monkeypatch.setenv("TRA_ALLOW_DEFAULT_DATA_DIR", "true")
    with pytest.raises(paths.DataDirIsolationError):
        paths.user_data_dir()


@pytest.mark.asyncio
async def test_persisted_report_folder_is_refused_without_isolation(unisolated):
    """A scratch copy of the operator's database carries the persisted report
    folder. Without the guard that path would be reused as-is."""
    from app.modules.reports.output_dir import resolve_reports_root

    operator_folder = unisolated / "operator-desktop"

    class _Repo:
        async def get(self, key):
            return str(operator_folder)

        async def set(self, key, value):  # pragma: no cover — must not run
            raise AssertionError("a scratch process must not persist a folder")

    with pytest.raises(paths.DataDirIsolationError):
        await resolve_reports_root(_Repo(), settings_override=None)
    assert not operator_folder.exists()
