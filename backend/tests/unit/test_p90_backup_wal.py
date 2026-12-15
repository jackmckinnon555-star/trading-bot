"""P.90 B7 — backups must capture WAL-resident state.

The old `shutil.copy2` snapshot copied ONLY the main DB file; on the
operator's box 4.1MB of a 4.3MB database was sitting in the ``-wal``
file, so every backup silently missed ~half the state. `run_backup` now
snapshots via ``VACUUM INTO`` (complete: main + WAL, atomic), with a
main+wal file-copy fallback.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from scripts.backup_db import run_backup


def _make_wal_db(path: Path) -> sqlite3.Connection:
    """A WAL-mode DB with a committed row still sitting in the -wal file.
    The writer connection is kept OPEN (like the live app) so sqlite's
    close-time checkpoint can't fold the WAL back into the main file."""
    con = sqlite3.connect(str(path))
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE t (v TEXT)")
    con.commit()
    con.execute("INSERT INTO t VALUES ('committed-but-in-wal')")
    con.commit()
    return con


def test_backup_captures_wal_content(tmp_path):
    src = tmp_path / "trading.db"
    writer = _make_wal_db(src)
    try:
        # Prove the scenario: the committed row lives in a non-empty WAL.
        wal = Path(str(src) + "-wal")
        assert wal.exists() and wal.stat().st_size > 0

        res = run_backup(src=src, dest_dir=tmp_path / "backups", force=True)
        assert res.success and res.dest_path
        assert res.method == "vacuum"

        bcon = sqlite3.connect(res.dest_path)
        try:
            rows = bcon.execute("SELECT v FROM t").fetchall()
        finally:
            bcon.close()
        assert ("committed-but-in-wal",) in rows
    finally:
        writer.close()


def test_backup_falls_back_to_copy_with_wal_sibling(tmp_path, monkeypatch):
    src = tmp_path / "trading.db"
    writer = _make_wal_db(src)
    try:

        class _BrokenSqlite:
            @staticmethod
            def connect(*a, **k):
                raise RuntimeError("vacuum unavailable")

        # Force the VACUUM path to fail → the copy fallback must bring the
        # -wal sibling along so the snapshot still replays to full state.
        monkeypatch.setitem(
            __import__("sys").modules, "sqlite3", _BrokenSqlite
        )
        try:
            res = run_backup(
                src=src, dest_dir=tmp_path / "backups", force=True
            )
        finally:
            monkeypatch.undo()
        assert res.success and res.method == "copy"
        assert Path(str(res.dest_path) + "-wal").exists()

        bcon = sqlite3.connect(res.dest_path)
        try:
            rows = bcon.execute("SELECT v FROM t").fetchall()
        finally:
            bcon.close()
        assert ("committed-but-in-wal",) in rows
    finally:
        writer.close()


def test_prune_removes_wal_siblings(tmp_path):
    import os
    import time

    dest_dir = tmp_path / "backups"
    dest_dir.mkdir()
    old = dest_dir / "trading-20200101-000000.db"
    old.write_bytes(b"stale")
    old_wal = Path(str(old) + "-wal")
    old_wal.write_bytes(b"stale-wal")
    stale_ts = time.time() - 90 * 86400
    os.utime(old, (stale_ts, stale_ts))
    os.utime(old_wal, (stale_ts, stale_ts))

    src = tmp_path / "trading.db"
    writer = _make_wal_db(src)
    try:
        res = run_backup(src=src, dest_dir=dest_dir, force=True)
    finally:
        writer.close()
    assert res.success
    assert res.pruned_count == 1
    assert not old.exists()
    assert not old_wal.exists()
