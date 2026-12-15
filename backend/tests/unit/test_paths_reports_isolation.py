"""P.83 — reports_output_dir must honor TRA_DATA_DIR isolation.

THE regression pin for the 2026-07-20 incident: a launch-verify scratch
instance (empty DB) overwrote all six of the operator's real Desktop
report files with zero-data versions, because the reports resolver was
the one path the TRA_DATA_DIR isolation never covered.
"""
from __future__ import annotations

from pathlib import Path

from app import paths


def test_tra_data_dir_wins_over_everything(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("TRA_DATA_DIR", str(tmp_path))
    p = paths.reports_output_dir()
    assert p == tmp_path / "reports"
    assert p.is_dir()


def test_isolation_ignores_the_settings_override(monkeypatch, tmp_path: Path):
    """A scratch instance may load the operator's settings file — the
    override must NOT beat isolation."""
    monkeypatch.setenv("TRA_DATA_DIR", str(tmp_path))
    elsewhere = tmp_path / "operator-choice"
    p = paths.reports_output_dir(str(elsewhere))
    assert p == tmp_path / "reports"
    assert not elsewhere.exists()


def test_without_isolation_override_still_honored(monkeypatch, tmp_path: Path):
    # P.99 — a pytest process needs the explicit opt-in to run unisolated.
    monkeypatch.setenv("TRA_ALLOW_DEFAULT_DATA_DIR", "1")
    monkeypatch.delenv("TRA_DATA_DIR", raising=False)
    target = tmp_path / "my-reports"
    p = paths.reports_output_dir(str(target))
    assert p == target
    assert p.is_dir()


# ─────────── P.83 — persisted resolver (output_dir module) ───────────


import pytest  # noqa: E402

from app.modules.reports.output_dir import resolve_reports_root  # noqa: E402


class _StateRepo:
    def __init__(self):
        self.store: dict[str, object] = {}

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value):
        self.store[key] = value


@pytest.mark.asyncio
async def test_resolver_persists_first_resolution(monkeypatch, tmp_path: Path):
    # P.99 — opt in to running unisolated, and point the Desktop chain at tmp
    # so the fresh resolution never touches the operator's real Desktop.
    desk = tmp_path / "desk"
    desk.mkdir()
    monkeypatch.setattr(paths, "_candidate_desktop_dirs", lambda: [desk])
    monkeypatch.setenv("TRA_ALLOW_DEFAULT_DATA_DIR", "1")
    monkeypatch.delenv("TRA_DATA_DIR", raising=False)
    repo = _StateRepo()
    target = tmp_path / "chosen"
    first = await resolve_reports_root(repo, settings_override=None)
    # Whatever it resolved got persisted...
    assert repo.store["reports_output_dir_resolved"] == str(first)
    # ...and a pre-seeded WRITABLE persisted value is reused verbatim.
    repo.store["reports_output_dir_resolved"] = str(target)
    assert await resolve_reports_root(repo, settings_override=None) == target


@pytest.mark.asyncio
async def test_resolver_isolation_never_persists(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("TRA_DATA_DIR", str(tmp_path))
    repo = _StateRepo()
    p = await resolve_reports_root(repo, settings_override=None)
    assert p == tmp_path / "reports"
    assert repo.store == {}  # a scratch instance never poisons state
