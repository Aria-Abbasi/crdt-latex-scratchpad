"""Synchronous SQLAlchemy engine, executed off the event loop.

SQLAlchemy's asyncio extension requires greenlet, which is not part of the
runtime dependency set here. The repository therefore uses the synchronous
engine and hands every statement to a worker thread with asyncio.to_thread.
The event loop never blocks, and SQLite stays fast because writes are small and
serialised by WAL plus a process-wide write lock in the repository.

SQLite is configured with WAL journaling, foreign keys, a busy timeout and
NORMAL synchronous mode: the durability/throughput point that suits a
collaboration relay that checkpoints every few seconds.
"""

from __future__ import annotations

import asyncio
from typing import Any

from sqlalchemy import Engine, event, text
from sqlalchemy import create_engine as sqlalchemy_create_engine
from sqlalchemy.pool import StaticPool

from server.config import Settings
from server.models import Base


def _apply_sqlite_pragmas(dbapi_connection: Any, _record: Any) -> None:
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=10000")
        cursor.execute("PRAGMA synchronous=NORMAL")
    finally:
        cursor.close()


def create_engine(settings: Settings, *, echo: bool = False) -> Engine:
    path = settings.sqlite_path
    if path is not None and str(path) not in {":memory:", ""}:
        path.parent.mkdir(parents=True, exist_ok=True)
    kwargs: dict[str, Any] = {"echo": echo, "pool_pre_ping": True}
    if settings.is_sqlite:
        kwargs["connect_args"] = {"timeout": 30, "check_same_thread": False}
        if path is not None and str(path) == ":memory:":
            kwargs["poolclass"] = StaticPool
    engine = sqlalchemy_create_engine(settings.database_url, **kwargs)
    if settings.is_sqlite:
        event.listen(engine, "connect", _apply_sqlite_pragmas)
    return engine


def _create_schema(engine: Engine) -> None:
    Base.metadata.create_all(engine)


async def create_schema(engine: Engine) -> None:
    await asyncio.to_thread(_create_schema, engine)


def _ping(engine: Engine) -> bool:
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def ping(engine: Engine) -> bool:
    return await asyncio.to_thread(_ping, engine)


async def dispose(engine: Engine) -> None:
    await asyncio.to_thread(engine.dispose)
