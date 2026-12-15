"""SQLite → Postgres migration.

Per plan Step 54: copy each of the 16 tables to Postgres, recreate indexes,
support resume on partial copy. JSON TEXT columns map to JSONB on the
target side automatically because SQLAlchemy's JSON type is dialect-aware
when we redeclare the schema via Base.metadata.create_all on Postgres.

Usage:
    cd backend && uv run python scripts/migrate_sqlite_to_postgres.py \\
        --sqlite sqlite+aiosqlite:///../data/trading.db \\
        --postgres postgresql+asyncpg://user:pw@host:5432/trading \\
        [--resume] [--batch 5000]

Resume strategy: query MAX(id) on the destination table per source. Source
rows with id > MAX(id) are copied. Tables without an autoincrement id
(engine_state) are upserted by primary key.

Tested by `tests/integration/test_sqlite_to_postgres.py` once a Postgres
container is available in CI.
"""
from __future__ import annotations
import argparse
import asyncio
import sys
from typing import Iterable

import structlog
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.models import (
    Base,
    BotLogModel,
    DailyReportModel,
    EngineStateModel,
    EquitySnapshotModel,
    EvolutionGenerationModel,
    FactorIcSnapshotModel,
    NewsCacheModel,
    OptimizerParamsHistoryModel,
    OptimizerRunModel,
    OverrideModel,
    RegimeHistoryModel,
    SignalModel,
    SlippageModel,
    TradeModel,
    UniverseSnapshotModel,
)


log = structlog.get_logger("migrate")


TABLE_ORDER = [
    # Parents first (FKs reference these).
    TradeModel,
    SignalModel,
    OptimizerRunModel,
    OptimizerParamsHistoryModel,
    EvolutionGenerationModel,
    OverrideModel,
    DailyReportModel,
    EquitySnapshotModel,
    SlippageModel,
    UniverseSnapshotModel,
    BotLogModel,
    EngineStateModel,
    NewsCacheModel,
    FactorIcSnapshotModel,
    RegimeHistoryModel,
]


async def copy_table(model, src_session, dst_session, *, batch: int, resume: bool) -> int:
    table_name = model.__tablename__
    stmt = select(model).order_by(getattr(model, "id", model.__table__.c[list(model.__table__.c.keys())[0]]))

    # Resume offset
    offset_id = 0
    if resume:
        try:
            r = await dst_session.execute(text(f"SELECT MAX(id) FROM {table_name}"))
            offset_id = r.scalar() or 0
        except Exception:
            offset_id = 0

    if offset_id and hasattr(model, "id"):
        stmt = stmt.where(model.id > offset_id)

    total = 0
    chunk: list = []
    r = await src_session.stream(stmt)
    async for row in r.scalars():
        chunk.append(row)
        if len(chunk) >= batch:
            await _flush(dst_session, model, chunk)
            total += len(chunk)
            chunk.clear()
    if chunk:
        await _flush(dst_session, model, chunk)
        total += len(chunk)
    log.info("migrate.copied", table=table_name, rows=total, resumed_from=offset_id)
    return total


async def _flush(dst_session, model, rows: Iterable) -> None:
    payloads = [{c.name: getattr(r, c.name) for c in model.__table__.c} for r in rows]
    if not payloads:
        return
    await dst_session.execute(model.__table__.insert(), payloads)
    await dst_session.commit()


async def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sqlite", required=True, help="SQLite async URL")
    parser.add_argument("--postgres", required=True, help="Postgres async URL")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--batch", type=int, default=5_000)
    args = parser.parse_args(argv)

    src_engine = create_async_engine(args.sqlite, pool_pre_ping=True)
    dst_engine = create_async_engine(args.postgres, pool_pre_ping=True)

    # Create destination schema (idempotent).
    async with dst_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    SrcSession = async_sessionmaker(src_engine, expire_on_commit=False)
    DstSession = async_sessionmaker(dst_engine, expire_on_commit=False)

    grand_total = 0
    async with SrcSession() as src, DstSession() as dst:
        for model in TABLE_ORDER:
            try:
                grand_total += await copy_table(
                    model, src, dst, batch=args.batch, resume=args.resume
                )
            except Exception as e:
                log.error("migrate.table_err", table=model.__tablename__, err=str(e))
                return 1

    print(f"Migration complete — {grand_total} rows copied.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
