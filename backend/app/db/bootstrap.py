"""First-run database bootstrap for the desktop distribution.

When TRA Trading is launched as a packaged app, there is no developer
shell to run `alembic upgrade head` from. This module handles schema
init programmatically:

  - Fresh DB (file doesn't exist OR is empty): create_all() against the
    current ORM, then stamp alembic head so future versions can upgrade
    incrementally.
  - Existing DB: run `alembic upgrade head` programmatically against the
    bundled `alembic/` tree.

Resolution of the `alembic/` directory in a packaged binary:
  - Dev: `<repo>/backend/alembic`
  - PyInstaller --onefile: extracted to `sys._MEIPASS/alembic`

`bootstrap_database(database_url)` is idempotent and safe to call on
every launch.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import structlog
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import create_async_engine

from app.db.models import Base

log = structlog.get_logger("db.bootstrap")


def _alembic_root() -> Path:
    """Locate the bundled alembic directory.

    Order of resolution:
      1. PyInstaller `_MEIPASS` (one-file mode extraction dir)
      2. Walk up from this file (development checkout)
    """
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidate = Path(meipass) / "alembic"
        if candidate.exists():
            return candidate
    # Walk up: app/db/bootstrap.py → app/db → app → backend
    here = Path(__file__).resolve()
    for ancestor in [here.parent.parent.parent, here.parent.parent.parent.parent]:
        candidate = ancestor / "alembic"
        if candidate.exists():
            return candidate
    raise RuntimeError(
        "alembic directory not found — neither in _MEIPASS nor in dev checkout"
    )


def _alembic_ini_path() -> Path:
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidate = Path(meipass) / "alembic.ini"
        if candidate.exists():
            return candidate
    here = Path(__file__).resolve()
    for ancestor in [here.parent.parent.parent, here.parent.parent.parent.parent]:
        candidate = ancestor / "alembic.ini"
        if candidate.exists():
            return candidate
    # Synthesize one if it's missing (PyInstaller hook may not bundle it).
    return Path("alembic.ini")  # caller falls back to programmatic config


async def _has_existing_schema(database_url: str) -> bool:
    """True when the DB file exists AND has alembic_version OR our tables."""
    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as conn:
            def _check(sync_conn) -> bool:
                insp = inspect(sync_conn)
                tables = set(insp.get_table_names())
                return "alembic_version" in tables or "trades" in tables
            return await conn.run_sync(_check)
    finally:
        await engine.dispose()


def _build_alembic_config(database_url: str):
    """Return a programmatic Alembic Config object pointing at our migrations."""
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(_alembic_root()))
    cfg.set_main_option("sqlalchemy.url", database_url)
    return cfg


async def bootstrap_database(database_url: str) -> dict:
    """Idempotent schema bootstrap. Returns {action, head_revision}.

    - "created"    : DB was empty/missing; ran create_all + stamped head
    - "upgraded"   : DB had old schema; ran alembic upgrade
    - "current"    : already at head

    After the migration/stamp step a best-effort schema *reconcile* runs
    (`_reconcile_schema`) which additively patches any model↔DB drift —
    see that function's docstring for why this is necessary.
    """
    has_schema = await _has_existing_schema(database_url)

    loop = asyncio.get_event_loop()

    if not has_schema:
        log.info("bootstrap.creating_schema", url=_redact(database_url))
        engine = create_async_engine(database_url)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
        finally:
            await engine.dispose()

        # Stamp alembic head so future migrations apply incrementally.
        # Alembic's env.py uses `asyncio.run(...)` internally, which cannot
        # be called from inside an already-running event loop. Run it in
        # an executor thread to give it a fresh thread-local loop.
        head_rev = await loop.run_in_executor(None, _stamp_head, database_url)
        result = {"action": "created", "head_revision": head_rev}
    else:
        # Existing schema → run alembic upgrade head (also via executor for
        # the same `asyncio.run` reason).
        head_rev = await loop.run_in_executor(None, _upgrade_to_head, database_url)
        result = {"action": "upgraded_or_current", "head_revision": head_rev}

    # P.45.F — self-heal model↔DB drift (additive only). Best-effort: a
    # reconcile failure must NEVER block boot — the app already tolerates a
    # missing column (the ORM query just errors and is caught), so a hard
    # failure here would be strictly worse than leaving the drift.
    try:
        fixed = await loop.run_in_executor(None, _reconcile_schema, database_url)
        if fixed:
            log.warning("bootstrap.schema_reconciled", patched=fixed)
    except Exception as e:  # noqa: BLE001 — best-effort, must not block boot
        log.warning("bootstrap.schema_reconcile_failed", err=str(e))

    return result


def _reconcile_schema(database_url: str) -> list[str]:
    """Additively patch model↔DB drift — best-effort, never destructive.

    The fresh-DB bootstrap path runs `create_all()` then *stamps* alembic
    head without executing the migration DDL. That is only correct when the
    ORM model is a perfect mirror of the cumulative migration schema. When
    they drift — a column a migration adds but the `create_all`-era model
    lacked — the DB ends up stamped *past* a migration whose DDL never ran,
    and `alembic upgrade head` on later launches is a no-op (already at
    head). Every ORM query that references the missing column then fails
    forever (observed: `no such column: trades.note` wedging the
    orchestrator's open-positions load every tick).

    This reconciler closes that gap on every launch:
      - missing tables  → `create_all(checkfirst=True)` (idempotent)
      - missing columns → `ALTER TABLE ... ADD COLUMN`

    It is purely additive — it never drops or alters an existing column,
    so it cannot lose data. The ORM model is the source of truth for what
    the running app's queries expect, so reconciling toward it guarantees
    every column the ORM references exists. Returns the list of patched
    `table` / `table.column` identifiers (empty when already consistent).
    """
    from sqlalchemy import create_engine
    from sqlalchemy import inspect as sa_inspect
    from sqlalchemy.dialects import sqlite as sqlite_dialect
    from sqlalchemy.schema import CreateColumn

    sync_url = database_url.replace("sqlite+aiosqlite", "sqlite", 1)
    engine = create_engine(sync_url)
    fixed: list[str] = []
    try:
        # 1. Missing tables — create_all with checkfirst only creates the
        #    absent ones; existing tables are left untouched.
        before = set(sa_inspect(engine).get_table_names())
        Base.metadata.create_all(engine, checkfirst=True)
        after = set(sa_inspect(engine).get_table_names())
        for new_table in sorted(after - before):
            fixed.append(new_table)

        # 2. Missing columns on tables that already existed.
        dialect = sqlite_dialect.dialect()
        insp = sa_inspect(engine)
        for table in Base.metadata.sorted_tables:
            try:
                db_cols = {c["name"] for c in insp.get_columns(table.name)}
            except Exception:  # noqa: BLE001 — table absent/unreadable
                continue
            if not db_cols:
                continue
            for col in table.columns:
                if col.name in db_cols:
                    continue
                if not col.nullable and col.server_default is None:
                    # SQLite refuses `ADD COLUMN ... NOT NULL` without a
                    # constant default on an existing (possibly
                    # non-empty) table. Add the column NULLABLE instead
                    # — the ORM still enforces NOT NULL on new inserts,
                    # and a present-but-nullable column beats a missing
                    # one that crashes every query referencing it.
                    coltype = col.type.compile(dialect=dialect)
                    col_sql = f'"{col.name}" {coltype}'
                else:
                    # Nullable, or NOT NULL WITH a server_default —
                    # CreateColumn renders the DEFAULT clause that lets
                    # SQLite satisfy existing rows.
                    col_sql = str(
                        CreateColumn(col).compile(dialect=dialect)
                    ).strip()
                ddl = f'ALTER TABLE "{table.name}" ADD COLUMN {col_sql}'
                try:
                    with engine.begin() as conn:
                        conn.execute(text(ddl))
                    fixed.append(f"{table.name}.{col.name}")
                except Exception as e:  # noqa: BLE001 — isolate one bad col
                    log.warning(
                        "bootstrap.reconcile_column_failed",
                        column=f"{table.name}.{col.name}",
                        err=str(e),
                    )

        # 3. P.72 — guarantee the `engine_state` upsert arbiter exists.
        #    EngineStateRepo.set() does `INSERT ... ON CONFLICT ("key")`.
        #    The ORM declares `key` as the sole PK (fresh installs use
        #    create_all → the arbiter is the PK, so this is a no-op). But
        #    migration 0006 recreated engine_state with a COMPOSITE PK
        #    (tenant_id, key), under which `ON CONFLICT ("key")` has no
        #    matching unique constraint and every set() raises. Any DB that
        #    was actually built through 0006 (not shipped — fresh installs
        #    never run migrations from empty) would break. A unique index on
        #    `key` alone restores the arbiter. engine_state is global
        #    (the repo never writes tenant_id), so `key` is unique in
        #    practice → the index can't collide. Idempotent + additive.
        try:
            if "engine_state" in set(sa_inspect(engine).get_table_names()):
                with engine.begin() as conn:
                    conn.execute(text(
                        'CREATE UNIQUE INDEX IF NOT EXISTS '
                        'uq_engine_state_key ON engine_state("key")'
                    ))
        except Exception as e:  # noqa: BLE001 — never block boot
            log.warning("bootstrap.engine_state_arbiter_heal_failed", err=str(e))
    finally:
        engine.dispose()
    return fixed


def _stamp_head(database_url: str) -> str:
    """Stamp the alembic_version table to head without running migrations.

    Used when create_all() has already produced the current schema.
    """
    from alembic import command

    cfg = _build_alembic_config(database_url)
    try:
        command.stamp(cfg, "head")
    except Exception as e:
        log.warning("bootstrap.stamp_failed", err=str(e))
        return ""
    return _current_head(database_url)


def _upgrade_to_head(database_url: str) -> str:
    from alembic import command

    cfg = _build_alembic_config(database_url)
    try:
        command.upgrade(cfg, "head")
        log.info("bootstrap.upgraded_to_head")
    except Exception as e:
        log.exception("bootstrap.upgrade_failed", err=str(e))
        raise
    return _current_head(database_url)


def _current_head(database_url: str) -> str:
    """Read alembic_version after a stamp/upgrade."""
    sync_url = database_url.replace("sqlite+aiosqlite", "sqlite", 1)
    from sqlalchemy import create_engine
    engine = create_engine(sync_url)
    try:
        with engine.connect() as conn:
            result = conn.execute(text("SELECT version_num FROM alembic_version"))
            row = result.first()
            return row[0] if row else ""
    finally:
        engine.dispose()


def _redact(url: str) -> str:
    """Avoid logging credentials in postgres URLs."""
    if "@" not in url:
        return url
    head, tail = url.rsplit("@", 1)
    proto, _ = head.split("://", 1)
    return f"{proto}://***@{tail}"


def bootstrap_database_sync(database_url: str) -> dict:
    """Convenience wrapper for callers in a sync context (e.g. CLI entry)."""
    return asyncio.run(bootstrap_database(database_url))
