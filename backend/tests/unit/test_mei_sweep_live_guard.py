"""P.54 — `_cleanup_stale_mei_dirs` must never gut a LIVE instance.

Windows only locks files with open handles (the exe image, loaded
DLLs); plain data files inside a running instance's `_MEI` extraction
dir (certifi CA bundle, bundled key JSON) used to be deleted by the
old `rmtree(ignore_errors=True)` sweep — observed breaking a running
instance during the p41.7.8 launch-verify. The fix probes with a
directory RENAME first: a rename fails when ANY handle is open inside
the tree, so only truly-stale dirs are removed.
"""
from __future__ import annotations

import sys

import cli


def _run_sweep(monkeypatch, tmp_path):
    import tempfile

    monkeypatch.setattr(cli, "IS_FROZEN", True)
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    # The current process has no _MEIPASS in tests — simulate one so
    # the own-dir skip branch is exercised too.
    own = tmp_path / "_MEI00SELF"
    own.mkdir(exist_ok=True)
    monkeypatch.setattr(sys, "_MEIPASS", str(own), raising=False)
    cli._cleanup_stale_mei_dirs()
    return own


def test_sweep_removes_truly_stale_dir(monkeypatch, tmp_path):
    stale = tmp_path / "_MEI12345"
    stale.mkdir()
    (stale / "cacert.pem").write_text("stale leftovers")
    _run_sweep(monkeypatch, tmp_path)
    assert not stale.exists()
    assert not (tmp_path / "_MEI12345.stale-sweep").exists()


def test_sweep_skips_dir_with_open_handle(monkeypatch, tmp_path):
    """A second RUNNING instance holds open handles inside its _MEI
    dir — the rename probe must refuse and leave every file intact."""
    if sys.platform != "win32":
        import pytest

        pytest.skip("open-handle rename semantics are Windows-specific")
    live = tmp_path / "_MEI67890"
    live.mkdir()
    cacert = live / "cacert.pem"
    cacert.write_text("CA bundle of a live instance")
    key_json = live / "builtin_data_key.json"
    key_json.write_text("{}")
    with open(live / "held.dll", "w") as held:
        held.write("loaded module")
        held.flush()
        _run_sweep(monkeypatch, tmp_path)
        # Dir not renamed away, data files untouched.
        assert live.exists()
        assert cacert.exists()
        assert key_json.exists()


def test_sweep_never_touches_own_extraction_dir(monkeypatch, tmp_path):
    own = _run_sweep(monkeypatch, tmp_path)
    assert own.exists()
