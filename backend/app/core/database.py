"""SQLAlchemy asynchronous database session and engine setup."""

import json
from collections.abc import AsyncGenerator
from datetime import date, datetime
from decimal import Decimal
from sqlite3 import Connection as SQLite3Connection

from sqlalchemy import Engine, event
from sqlalchemy.dialects.sqlite.aiosqlite import AsyncAdapt_aiosqlite_connection
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.core.config import settings


class Base(DeclarativeBase):
    pass


@event.listens_for(Engine, "connect")
def set_sqlite_pragma(dbapi_connection, connection_record):
    """Ensure SQLite connections (both sync sqlite3 and async aiosqlite) enforce foreign keys."""
    if isinstance(dbapi_connection, (SQLite3Connection, AsyncAdapt_aiosqlite_connection)):
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
        finally:
            cursor.close()


def _custom_json_serializer(obj):
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    raise TypeError(f"Object of type {type(obj)} is not JSON serializable")


def json_dumps(obj):
    return json.dumps(obj, default=_custom_json_serializer)


# Normalize database URL for async drivers
db_url = settings.DATABASE_URL
if db_url.startswith("postgresql://"):
    db_url = db_url.replace("postgresql://", "postgresql+asyncpg://", 1)
elif db_url.startswith("postgres://"):
    db_url = db_url.replace("postgres://", "postgresql+asyncpg://", 1)
elif db_url.startswith("sqlite://"):
    db_url = db_url.replace("sqlite://", "sqlite+aiosqlite://", 1)

# Configure engine with SQLite and PostgreSQL connection pool compatibility
engine_args = {
    "echo": False,
    "future": True,
    "json_serializer": json_dumps,
}

if db_url.startswith("sqlite"):
    engine_args["connect_args"] = {"check_same_thread": False}

engine: AsyncEngine = create_async_engine(db_url, **engine_args)

async_session_factory = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False,
)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency for obtaining an isolated async database session."""
    async with async_session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


async def get_mutation_db() -> AsyncGenerator[AsyncSession, None]:
    """Open a dedicated transaction before any mutation-route database read."""
    if db_url.startswith("sqlite"):
        async with engine.connect() as connection:
            await connection.exec_driver_sql("BEGIN IMMEDIATE")
            async with AsyncSession(
                bind=connection,
                join_transaction_mode="create_savepoint",
                expire_on_commit=False,
                autoflush=False,
            ) as session:
                try:
                    yield session
                    await session.commit()
                    await connection.commit()
                except Exception:
                    await session.rollback()
                    await connection.rollback()
                    raise
        return

    async with async_session_factory() as session:
        try:
            async with session.begin():
                yield session
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


async def init_db() -> None:
    """Initializes schema tables on startup for local dev/testing with SQLite.

    In production environments, schema evolution is managed via Alembic migrations.
    """
    if settings.ENV != "production" and db_url.startswith("sqlite"):
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
