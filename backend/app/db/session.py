"""Async SQLAlchemy session with WAL pragmas applied at connection time.

Per plan §3.1 (Concurrency model):
- All writes go through WriteQueue (single writer task)
- Reads bypass the queue and use the connection pool directly
- WAL pragmas: journal_mode=WAL, synchronous=NORMAL, busy_timeout=5000,
  mmap_size=256MB, cache_size=64MB, temp_store=MEMORY, foreign_keys=ON
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

PRAGMAS = [
    "PRAGMA journal_mode=WAL",
    "PRAGMA synchronous=NORMAL",       # safe with WAL, ~10x faster than FULL
    "PRAGMA busy_timeout=5000",         # 5s wait on locks before erroring
    "PRAGMA foreign_keys=ON",
    "PRAGMA temp_store=MEMORY",
    "PRAGMA cache_size=-65536",          # 64 MiB page cache (negative = KB)
    "PRAGMA mmap_size=268435456",       # 256 MiB memory-mapped I/O
    "PRAGMA wal_autocheckpoint=1000",   # auto-checkpoint at 1000 pages
]


class Database:
    """Encapsulates the async engine + session factory + PRAGMA setup."""

    def __init__(self, engine: AsyncEngine, sessionmaker: async_sessionmaker[AsyncSession]):
        self.engine = engine
        self.sessionmaker = sessionmaker

    @classmethod
    async def connect(cls, url: str) -> Database:
        engine = create_async_engine(
            url,
            echo=False,
            pool_pre_ping=True,
            connect_args={"check_same_thread": False} if "sqlite" in url else {},
            pool_size=8 if "sqlite" not in url else 1,  # SQLite single-writer
            max_overflow=0 if "sqlite" not in url else 0,
        )
        sessionmaker = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        return cls(engine, sessionmaker)

    async def run_pragmas(self) -> None:
        """Apply WAL + perf pragmas at connection time."""
        if "sqlite" not in str(self.engine.url):
            return  # Postgres needs no pragmas
        async with self.engine.begin() as conn:
            for pragma in PRAGMAS:
                await conn.execute(text(pragma))

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        async with self.sessionmaker() as sess:
            yield sess

    async def close(self) -> None:
        await self.engine.dispose()
