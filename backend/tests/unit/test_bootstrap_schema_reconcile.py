"""P.45.F — `_reconcile_schema` self-heals model↔DB schema drift.

The fresh-DB bootstrap path runs `create_all()` then *stamps* alembic
head without executing the migration DDL. If the ORM model and the
cumulative migration schema ever drift, the DB ends up stamped past a
migration whose columns never got created — and `alembic upgrade head`
on later launches is a no-op. Every ORM query referencing the missing
column then fails forever (observed live: `no such column:
trades.note` wedged the orchestrator's open-positions load every tick).

`bootstrap_database()` now runs `_reconcile_schema()` after the
migration/stamp step. These tests prove that function additively
restores a missing column AND a missing table, without disturbing
existing rows.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from sqlalchemy import create_engine

from app.db.bootstrap import _reconcile_schema
from app.db.models import Base


def _cols(db_path: Path, table: str) -> set[str]:
    c = sqlite3.connect(str(db_path))
    try:
        return {r[1] for r in c.execute(f"PRAGMA table_info({table})").fetchall()}
    finally:
        c.close()


def _tables(db_path: Path) -> set[str]:
    c = sqlite3.connect(str(db_path))
    try:
        return {
            r[0]
            for r in c.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
    finally:
        c.close()


def _fresh_db(tmp_path: Path, name: str) -> tuple[Path, str]:
    """A DB with the full current-model schema (no alembic)."""
    db_file = tmp_path / name
    url = f"sqlite:///{db_file.as_posix()}"
    engine = create_engine(url)
    Base.metadata.create_all(engine)
    engine.dispose()
    return db_file, url


def test_reconcile_restores_missing_column(tmp_path: Path):
    """A column dropped out-of-band is re-added by reconcile."""
    db_file, url = _fresh_db(tmp_path, "drift_col.db")
    assert "note" in _cols(db_file, "trades")

    c = sqlite3.connect(str(db_file))
    c.execute("ALTER TABLE trades DROP COLUMN note")
    c.commit()
    c.close()
    assert "note" not in _cols(db_file, "trades")

    fixed = _reconcile_schema(url)
    assert "trades.note" in fixed
    assert "note" in _cols(db_file, "trades")


def test_reconcile_restores_not_null_column_with_default(tmp_path: Path):
    """A NOT NULL column is re-added using its server_default — SQLite
    rejects a NOT NULL ADD COLUMN without one."""
    db_file, url = _fresh_db(tmp_path, "drift_nn.db")
    assert "proposal_type" in _cols(db_file, "pending_review")

    c = sqlite3.connect(str(db_file))
    # Drop any index referencing the column first — SQLite blocks a
    # DROP COLUMN while an index still references it. (In the real drift
    # scenario the index never existed either; the test just has the
    # full current schema.)
    for (idx,) in c.execute(
        "SELECT name FROM sqlite_master WHERE type='index' "
        "AND tbl_name='pending_review'"
    ).fetchall():
        c.execute(f"DROP INDEX IF EXISTS {idx}")
    c.execute("ALTER TABLE pending_review DROP COLUMN proposal_type")
    c.commit()
    c.close()
    assert "proposal_type" not in _cols(db_file, "pending_review")

    fixed = _reconcile_schema(url)
    assert "pending_review.proposal_type" in fixed
    assert "proposal_type" in _cols(db_file, "pending_review")


def test_reconcile_restores_missing_table(tmp_path: Path):
    """A whole table dropped out-of-band is recreated by reconcile."""
    db_file, url = _fresh_db(tmp_path, "drift_table.db")
    assert "learning_state_snapshots" in _tables(db_file)

    c = sqlite3.connect(str(db_file))
    c.execute("DROP TABLE learning_state_snapshots")
    c.commit()
    c.close()
    assert "learning_state_snapshots" not in _tables(db_file)

    fixed = _reconcile_schema(url)
    assert "learning_state_snapshots" in fixed
    assert "learning_state_snapshots" in _tables(db_file)


def test_reconcile_adds_not_null_no_default_column_as_nullable(
    tmp_path: Path,
):
    """SQLite refuses `ADD COLUMN ... NOT NULL` (no default) on a
    populated table. Reconcile must still restore such a column —
    added NULLABLE — rather than silently giving up (the ORM keeps
    enforcing NOT NULL on inserts; a present column beats a missing
    one that crashes every query)."""
    db_file, url = _fresh_db(tmp_path, "nn_nodefault.db")

    c = sqlite3.connect(str(db_file))
    c.execute(
        "INSERT INTO trades "
        "(symbol, side, entry_time, entry_price, qty, status) "
        "VALUES ('AAPL','BUY','2026-05-21T14:00:00',250.0,10,'OPEN')"
    )
    c.commit()
    # `trades.qty` is NOT NULL with no server_default and is not part
    # of any index/constraint, so it drops cleanly.
    c.execute("ALTER TABLE trades DROP COLUMN qty")
    c.commit()
    c.close()
    assert "qty" not in _cols(db_file, "trades")

    fixed = _reconcile_schema(url)
    assert "trades.qty" in fixed
    assert "qty" in _cols(db_file, "trades")


def test_reconcile_is_noop_on_consistent_db(tmp_path: Path):
    """On an already-consistent DB the reconciler patches nothing."""
    _, url = _fresh_db(tmp_path, "clean.db")
    assert _reconcile_schema(url) == []


def test_reconcile_preserves_existing_rows(tmp_path: Path):
    """Re-adding a column must not disturb existing data."""
    db_file, url = _fresh_db(tmp_path, "preserve.db")

    c = sqlite3.connect(str(db_file))
    c.execute(
        "INSERT INTO trades "
        "(symbol, side, entry_time, entry_price, qty, status) "
        "VALUES ('AAPL', 'BUY', '2026-05-21T14:00:00', 250.0, 10, 'OPEN')"
    )
    c.commit()
    c.execute("ALTER TABLE trades DROP COLUMN note")
    c.commit()
    c.close()

    _reconcile_schema(url)

    c = sqlite3.connect(str(db_file))
    try:
        row = c.execute(
            "SELECT symbol, side, note FROM trades WHERE symbol='AAPL'"
        ).fetchone()
    finally:
        c.close()
    assert row == ("AAPL", "BUY", None)


def test_reconcile_accepts_aiosqlite_url(tmp_path: Path):
    """The async URL form is normalised to a sync sqlite URL."""
    db_file, _ = _fresh_db(tmp_path, "aio.db")
    c = sqlite3.connect(str(db_file))
    c.execute("ALTER TABLE trades DROP COLUMN note")
    c.commit()
    c.close()

    fixed = _reconcile_schema(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    assert "trades.note" in fixed
    assert "note" in _cols(db_file, "trades")
