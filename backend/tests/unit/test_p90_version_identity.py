"""P.90 B8 — version identity.

The app finally knows which release it is: `app/_version.py` carries
APP_VERSION ("dev" in source checkouts; the PyInstaller build stamps it
from installer/tra_trading.iss). /api/health and /api/health/summary
surface it, and the summary adds a best-effort local-installer scan so
"a newer build exists but isn't running" becomes visible to the operator.
"""
from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app import _version
from app.api.health import (
    _newest_local_installer_version,
    _parse_p_version,
    health,
    health_summary,
)


# ── harness (same SimpleNamespace pattern as test_health_idle_reason) ────


def _request(state) -> SimpleNamespace:
    return SimpleNamespace(app=SimpleNamespace(state=state))


def _engine_state_repo(values: dict):
    async def _get(key):
        return values.get(key)

    return SimpleNamespace(get=AsyncMock(side_effect=_get))


def _state(**overrides):
    base = dict(
        audit_cache_ready=True,
        audit_errors_1h_cached=0,
        audit_warnings_1h_cached=0,
        audit_critical_1h_cached=0,
        last_trade_entry_ts_cached=None,
        engine=SimpleNamespace(
            running=True, paused=False, kill=SimpleNamespace(killed=False)
        ),
        engine_state_repo=_engine_state_repo({"breaker_tier": {"tier": "OK"}}),
    )
    base.update(overrides)
    return SimpleNamespace(**base)


# ── the _version module itself ───────────────────────────────────────────


def test_version_module_exports_a_string():
    assert isinstance(_version.APP_VERSION, str)
    assert _version.APP_VERSION
    # The committed default is "dev" — the build stamp only exists inside
    # a PyInstaller bundle. A p-version here means a build artifact leaked
    # into the working tree (tra_trading.spec overwrote it).
    assert _version.APP_VERSION == "dev"


# ── p-version parsing / ordering ─────────────────────────────────────────


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("p48.2", (48, 2)),
        ("p48", (48,)),
        ("P48.3", (48, 3)),  # case-insensitive prefix
        (" p48.2 ", (48, 2)),  # tolerant of stray whitespace
        ("p48.2.1", (48, 2, 1)),
        ("dev", None),
        ("48.2", None),
        ("p", None),
        ("px.y", None),
        ("", None),
        (None, None),
        (48.2, None),
    ],
)
def test_parse_p_version(raw, expected):
    assert _parse_p_version(raw) == expected


def test_p_version_tuples_order_numerically():
    assert _parse_p_version("p48.2") < _parse_p_version("p48.3")
    # The whole reason for tuples: lexicographic strings get this wrong.
    assert _parse_p_version("p48.9") < _parse_p_version("p48.10")
    assert _parse_p_version("p48.10") < _parse_p_version("p49.0")


# ── _newest_local_installer_version ──────────────────────────────────────


def test_newest_installer_picks_numeric_max(tmp_path, monkeypatch):
    monkeypatch.setenv("TRA_INSTALLERS_DIR", str(tmp_path))
    for name in (
        "TraTrading-Setup-p48.2.exe",
        "TraTrading-Setup-p48.10.exe",
        "TraTrading-Setup-p48.9.exe",
        "TraTrading-Setup.exe",  # canonical version-less name — ignored
        "TraTrading-Setup-pabc.exe",  # garbage token — ignored
        "notes.txt",
    ):
        (tmp_path / name).write_bytes(b"")
    assert _newest_local_installer_version() == "p48.10"


def test_newest_installer_none_when_dir_empty(tmp_path, monkeypatch):
    monkeypatch.setenv("TRA_INSTALLERS_DIR", str(tmp_path))
    assert _newest_local_installer_version() is None


def test_newest_installer_none_when_dir_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("TRA_INSTALLERS_DIR", str(tmp_path / "nope"))
    assert _newest_local_installer_version() is None


# ── /api/health surfaces app_version ─────────────────────────────────────


@pytest.mark.asyncio
async def test_health_returns_app_version():
    state = SimpleNamespace(settings=SimpleNamespace(alpaca_paper=True))
    body = await health(_request(state))
    assert body["app_version"] == _version.APP_VERSION


# ── /api/health/summary — version + update-available ─────────────────────


@pytest.mark.asyncio
async def test_summary_surfaces_version_fields(tmp_path, monkeypatch):
    monkeypatch.setenv("TRA_INSTALLERS_DIR", str(tmp_path))  # empty → None
    body = await health_summary(_request(_state()))
    assert body["app_version"] == _version.APP_VERSION
    assert body["newest_installer_version"] is None
    assert body["update_available"] is False


@pytest.mark.asyncio
async def test_summary_update_available_when_newer_installer(
    tmp_path, monkeypatch
):
    (tmp_path / "TraTrading-Setup-p48.3.exe").write_bytes(b"")
    monkeypatch.setenv("TRA_INSTALLERS_DIR", str(tmp_path))
    monkeypatch.setattr("app.api.health.APP_VERSION", "p48.2")
    body = await health_summary(_request(_state()))
    assert body["app_version"] == "p48.2"
    assert body["newest_installer_version"] == "p48.3"
    assert body["update_available"] is True


@pytest.mark.asyncio
async def test_summary_no_update_when_running_newest(tmp_path, monkeypatch):
    (tmp_path / "TraTrading-Setup-p48.3.exe").write_bytes(b"")
    monkeypatch.setenv("TRA_INSTALLERS_DIR", str(tmp_path))
    monkeypatch.setattr("app.api.health.APP_VERSION", "p48.3")
    body = await health_summary(_request(_state()))
    assert body["update_available"] is False


@pytest.mark.asyncio
async def test_summary_dev_build_never_claims_update(tmp_path, monkeypatch):
    # A source checkout ("dev") can't be version-compared — the badge must
    # not nag the developer about every installer sitting in dist/.
    (tmp_path / "TraTrading-Setup-p48.3.exe").write_bytes(b"")
    monkeypatch.setenv("TRA_INSTALLERS_DIR", str(tmp_path))
    body = await health_summary(_request(_state()))
    assert body["newest_installer_version"] == "p48.3"
    assert body["update_available"] is False


@pytest.mark.asyncio
async def test_summary_installer_scan_cached_on_state(tmp_path, monkeypatch):
    # The 5s badge poll must not re-scan the filesystem: the first call
    # caches (ts, value) on app.state; a file added afterwards stays
    # invisible until the ~10 min TTL lapses.
    (tmp_path / "TraTrading-Setup-p48.2.exe").write_bytes(b"")
    monkeypatch.setenv("TRA_INSTALLERS_DIR", str(tmp_path))
    state = _state()
    body = await health_summary(_request(state))
    assert body["newest_installer_version"] == "p48.2"

    (tmp_path / "TraTrading-Setup-p48.3.exe").write_bytes(b"")
    body = await health_summary(_request(state))
    assert body["newest_installer_version"] == "p48.2"  # cached

    # Expire the cache → the new installer becomes visible.
    ts, value = state.installer_scan_cache
    state.installer_scan_cache = (ts - 601.0, value)
    body = await health_summary(_request(state))
    assert body["newest_installer_version"] == "p48.3"


# ── P.99 Batch 6 — the update chip can actually light ────────────────────


def test_env_dirs_split_on_pathsep(tmp_path, monkeypatch):
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    (a / "TraTrading-Setup-p49.9.exe").write_bytes(b"")
    (b / "TraTrading-Setup-p50.0.exe").write_bytes(b"")
    monkeypatch.setenv("TRA_INSTALLERS_DIR", os.pathsep.join([str(a), str(b)]))
    assert _newest_local_installer_version() == "p50.0"


def test_installed_build_looks_where_its_installer_ran(tmp_path, monkeypatch):
    """Before P.99 an installed build looked only beside its own exe (in
    Programs\\TraTrading), where no installer ever is — the chip never lit."""
    from app.api import health as health_mod

    monkeypatch.delenv("TRA_INSTALLERS_DIR", raising=False)
    app_dir = tmp_path / "Programs" / "TraTrading"
    app_dir.mkdir(parents=True)
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    (app_dir / "installer-source.txt").write_text(
        f"source_dir={downloads}\nversion=p50.0\n", encoding="utf-8"
    )
    (downloads / "TraTrading-Setup-p50.1.exe").write_bytes(b"")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(app_dir / "TraTrading.exe"))
    assert health_mod._installer_dirs() == [str(downloads), str(app_dir)]
    assert _newest_local_installer_version() == "p50.1"


def test_installed_build_without_a_note_still_looks_beside_the_exe(
    tmp_path, monkeypatch
):
    from app.api import health as health_mod

    monkeypatch.delenv("TRA_INSTALLERS_DIR", raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "TraTrading.exe"))
    assert health_mod._installer_dirs() == [str(tmp_path)]


def test_source_checkout_looks_in_the_repo_dist(monkeypatch):
    from app.api import health as health_mod

    monkeypatch.delenv("TRA_INSTALLERS_DIR", raising=False)
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    expected = Path(health_mod.__file__).resolve().parents[3] / "dist"
    assert health_mod._installer_dirs() == [str(expected)]
    # It really is the repo root, not a guess.
    assert (expected.parent / "installer" / "tra_trading.iss").is_file()


def test_no_developer_path_is_baked_in():
    from app.api import health as health_mod

    src = Path(health_mod.__file__).read_text(encoding="utf-8")
    assert "D:/Claude" not in src
    assert "D:\\Claude" not in src


def test_the_canonical_installer_is_read_from_its_version_resource(
    tmp_path, monkeypatch
):
    from app.api import health as health_mod

    (tmp_path / "TraTrading-Setup.exe").write_bytes(b"MZ")
    (tmp_path / "TraTrading-Setup-p49.9.exe").write_bytes(b"")
    monkeypatch.setenv("TRA_INSTALLERS_DIR", str(tmp_path))
    monkeypatch.setattr(health_mod, "_is_cloud_placeholder", lambda entry: False)
    monkeypatch.setattr(
        health_mod,
        "_pe_product_version",
        lambda path: "p50.1" if path.lower().endswith("tratrading-setup.exe") else None,
    )
    assert _newest_local_installer_version() == "p50.1"


def test_a_cloud_only_installer_is_never_opened(tmp_path, monkeypatch):
    from app.api import health as health_mod

    (tmp_path / "TraTrading-Setup.exe").write_bytes(b"MZ")
    monkeypatch.setenv("TRA_INSTALLERS_DIR", str(tmp_path))
    monkeypatch.setattr(health_mod, "_is_cloud_placeholder", lambda entry: True)
    monkeypatch.setattr(
        health_mod,
        "_pe_product_version",
        lambda path: pytest.fail("read the version of a cloud-only file"),
    )
    assert _newest_local_installer_version() is None


def test_folders_off_local_fixed_disks_are_skipped(tmp_path, monkeypatch):
    from app.api import health as health_mod

    (tmp_path / "TraTrading-Setup-p50.1.exe").write_bytes(b"")
    monkeypatch.setenv("TRA_INSTALLERS_DIR", str(tmp_path))
    monkeypatch.setattr(health_mod, "_is_fixed_drive", lambda directory: False)
    assert _newest_local_installer_version() is None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows version resources")
def test_reads_the_built_installers_own_product_version():
    """The ctypes reader against the real installer in dist/, when one is
    built on this machine."""
    from app.api import health as health_mod

    exe = Path(health_mod.__file__).resolve().parents[3] / "dist" / "TraTrading-Setup.exe"
    if not exe.is_file():
        pytest.skip("no built installer in dist/")
    version = health_mod._pe_product_version(str(exe))
    assert _parse_p_version(version) is not None, version


@pytest.mark.skipif(sys.platform != "win32", reason="Windows version resources")
def test_a_file_without_a_version_resource_has_no_version(tmp_path):
    from app.api import health as health_mod

    blank = tmp_path / "TraTrading-Setup.exe"
    blank.write_bytes(b"MZ not really an exe")
    assert health_mod._pe_product_version(str(blank)) is None


@pytest.mark.asyncio
async def test_a_slow_installer_scan_never_stalls_the_summary(monkeypatch):
    from app.api import health as health_mod

    release = threading.Event()
    calls = {"n": 0}

    def _slow_scan():
        calls["n"] += 1
        release.wait(5)
        return "p99.0"

    monkeypatch.setattr(health_mod, "_newest_local_installer_version", _slow_scan)
    monkeypatch.setattr(health_mod, "_INSTALLER_SCAN_TIMEOUT_S", 0.1)
    state = _state()
    try:
        started = time.monotonic()
        body = await health_summary(_request(state))
        assert time.monotonic() - started < 3.0
        assert body["newest_installer_version"] is None
        # A second poll while the scan is still running starts no new scan.
        await health_summary(_request(state))
        assert calls["n"] == 1
    finally:
        release.set()
    for _ in range(100):
        if not getattr(state, "installer_scan_inflight", False):
            break
        await asyncio.sleep(0.02)
    assert state.installer_scan_cache[1] == "p99.0"
