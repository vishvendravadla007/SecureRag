"""Async SQLAlchemy engine / session factory."""

from __future__ import annotations

from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import AsyncAdaptedQueuePool, NullPool, StaticPool

from app.models.base import Base

# In-memory SQLite (unit tests) needs a single StaticPool connection so every
# session shares the same ephemeral database. File-backed SQLite must NOT use
# StaticPool because concurrent async requests would share one DBAPI connection
# and clobber each other's uncommitted transactions.
_SQLITE_MEMORY_KWARGS: dict = {
    "poolclass": StaticPool,
    "connect_args": {"check_same_thread": False},
}
_SQLITE_FILE_KWARGS: dict = {
    "poolclass": NullPool,
    "connect_args": {"check_same_thread": False, "timeout": 30},
}
_ASYNC_POOL_KWARGS: dict = {"poolclass": AsyncAdaptedQueuePool, "pool_pre_ping": True}


def _is_memory_sqlite(database_url: str) -> bool:
    return ":memory:" in database_url or "mode=memory" in database_url


def _enable_sqlite_foreign_keys(dbapi_connection, _connection_record) -> None:
    """SQLite does not enforce foreign keys by default — turn them on."""
    if not hasattr(dbapi_connection, "cursor"):
        return
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=5000")
    finally:
        cursor.close()


def _enable_sqlite_wal(dbapi_connection, _connection_record) -> None:
    """Enable WAL mode on file-backed SQLite for safe concurrent reads/writes."""
    if not hasattr(dbapi_connection, "cursor"):
        return
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA journal_mode=WAL")
    finally:
        cursor.close()


def create_engine_and_factory(
    database_url: str, *, echo: bool = False
) -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    kwargs: dict = {"echo": echo, "future": True}
    is_sqlite = database_url.startswith("sqlite")
    is_memory = is_sqlite and _is_memory_sqlite(database_url)
    if is_sqlite:
        kwargs.update(_SQLITE_MEMORY_KWARGS if is_memory else _SQLITE_FILE_KWARGS)
    else:
        kwargs.update(_ASYNC_POOL_KWARGS)

    engine = create_async_engine(database_url, **kwargs)
    if is_sqlite:
        # Register per engine: this must never run on PostgreSQL connections.
        event.listen(engine.sync_engine, "connect", _enable_sqlite_foreign_keys)
        if not is_memory:
            event.listen(engine.sync_engine, "connect", _enable_sqlite_wal)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    return engine, factory


async def create_all(engine: AsyncEngine) -> None:
    """Create tables directly from the models (used by tests / smoke runs)."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def drop_all(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
