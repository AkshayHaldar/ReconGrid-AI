"""Pytest async configuration and test database fixtures."""

import importlib.util
import os
import sys


# Ensure fallback to pure-Python implementations if native C-extensions fail to load (e.g., Windows WDAC/AppLocker)
class _PurePyFinder:
    @classmethod
    def find_spec(cls, fullname, path=None, target=None):
        if "sqlalchemy" in fullname and fullname.endswith("_cy"):
            name = fullname.split(".")[-1]
            if path:
                for p in path:
                    py_file = os.path.join(p, name + ".py")
                    if os.path.isfile(py_file):
                        return importlib.util.spec_from_file_location(fullname, py_file)
        return None


sys.meta_path.insert(0, _PurePyFinder)

from collections.abc import AsyncGenerator

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.database import Base, engine_args, get_db
from app.core.rate_limit import rate_limiter
from app.main import app

# Ensure testing feature flags and webhook secrets are initialized for the test suite
settings.ENABLE_DEMO = True
settings.IS_TEST_MODE = True
if not settings.RAZORPAY_WEBHOOK_SECRET:
    settings.RAZORPAY_WEBHOOK_SECRET = "test_webhook_secret_key"

DEFAULT_SQLITE_URL = "sqlite+aiosqlite:///./test_recongrid.db"
DEFAULT_POSTGRES_URL = "postgresql+asyncpg://recongrid:recongrid@127.0.0.1:5432/recongrid"


def pytest_addoption(parser: pytest.Parser) -> None:
    try:
        parser.addoption(
            "--postgres",
            action="store_true",
            default=False,
            help="Run test suite against PostgreSQL database instead of SQLite",
        )
    except ValueError:
        pass


def get_test_database_url(pytestconfig: pytest.Config | None = None) -> str:
    if os.environ.get("TEST_DATABASE_URL"):
        return os.environ["TEST_DATABASE_URL"]
    if pytestconfig and pytestconfig.getoption("--postgres", default=False):
        return os.environ.get("POSTGRES_TEST_DATABASE_URL", DEFAULT_POSTGRES_URL)
    return DEFAULT_SQLITE_URL


def get_engine_args_for_url(db_url: str) -> dict:
    args = dict(engine_args)
    if db_url.startswith("sqlite"):
        args["connect_args"] = {"check_same_thread": False}
    else:
        args.pop("connect_args", None)
    return args


@pytest.fixture(autouse=True)
def reset_rate_limiter():
    """Request counts are process-wide; start every test with an empty window."""
    rate_limiter.reset()
    yield
    rate_limiter.reset()


@pytest.fixture(autouse=True)
async def setup_test_database(pytestconfig: pytest.Config, monkeypatch: pytest.MonkeyPatch):
    test_db_url = get_test_database_url(pytestconfig)
    curr_engine_args = get_engine_args_for_url(test_db_url)
    engine = create_async_engine(test_db_url, **curr_engine_args)
    async with engine.begin() as conn:
        if test_db_url.startswith("sqlite"):
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)
        else:
            await conn.run_sync(Base.metadata.create_all)
            await conn.execute(
                text(
                    "TRUNCATE TABLE bank_transactions, razorpay_settlements, "
                    "razorpay_refunds, reconciliation_logs, qa_interaction_logs, "
                    "processed_webhook_events, razorpay_adjustments, reconciliation_batches CASCADE;"
                )
            )

    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    # Background work owns a fresh session against the same isolated test database.
    monkeypatch.setattr("app.api.v1.webhooks.async_session_factory", session_factory)

    async def override_get_db() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise
            finally:
                await session.close()

    app.dependency_overrides[get_db] = override_get_db
    yield
    app.dependency_overrides.clear()
    if test_db_url.startswith("sqlite"):
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


@pytest.fixture
async def db_session(pytestconfig: pytest.Config) -> AsyncGenerator[AsyncSession, None]:
    test_db_url = get_test_database_url(pytestconfig)
    curr_engine_args = get_engine_args_for_url(test_db_url)
    engine = create_async_engine(test_db_url, **curr_engine_args)
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with session_factory() as session:
        yield session
        await session.commit()
    await engine.dispose()
