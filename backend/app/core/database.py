"""SQLAlchemy asynchronous database session and engine setup."""

import json
from collections.abc import AsyncGenerator
from datetime import UTC, date, datetime
from decimal import Decimal
from sqlite3 import Connection as SQLite3Connection

from sqlalchemy import Engine, event
from sqlalchemy import select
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


async def init_db() -> None:
    """Initializes schema tables on startup for local dev/testing with SQLite.

    In production environments, schema evolution is managed via Alembic migrations.
    """
    if settings.ENV != "production" and db_url.startswith("sqlite"):
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            bank_accounts = Base.metadata.tables.get("bank_accounts")
            existing = (await conn.execute(select(bank_accounts.c.id).limit(1))).scalar_one_or_none() if bank_accounts is not None else None
            if bank_accounts is not None and existing is None:
                now = datetime.now(UTC)
                await conn.execute(
                    bank_accounts.insert().values(
                        id="00000000-0000-0000-0000-000000000001",
                        name="Primary account",
                        bank_name="Unspecified",
                        account_number_last4="0000",
                        is_default=True,
                        is_active=True,
                        created_at=now,
                        updated_at=now,
                    )
                )
            claim_locks = Base.metadata.tables.get("settlement_claim_locks")
            if claim_locks is not None:
                await conn.execute(
                    claim_locks.insert().values(lock_key="global", touched_at=datetime.now(UTC)).prefix_with("OR IGNORE")
                )
