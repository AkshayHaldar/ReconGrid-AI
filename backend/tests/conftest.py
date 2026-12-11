"""Pytest async configuration and test database fixtures."""

import importlib.util
import os
import re
import sys
from pathlib import Path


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
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import ApiCredential, settings
from app.core.database import Base, engine_args, get_db, get_mutation_db
from app.main import app
from tests.api_client import TEST_API_TOKENS, test_token_digest

# Ensure testing feature flags and webhook secrets are initialized for the test suite
settings.ENABLE_DEMO = True
settings.IS_TEST_MODE = True
settings.ENV = "testing"
settings.AUTH_DEV_BYPASS = False
settings.ATTRIBUTION_SIGNING_KEY_ID = "test-primary"
settings.ATTRIBUTION_SIGNING_KEYRING_JSON = {
    "test-primary": "test-attribution-signing-key-material-32-bytes"
}
settings.API_CREDENTIALS_JSON = [
    ApiCredential(token_sha256=test_token_digest(role), user_id=f"test:{role.lower()}", role=role)
    for role in TEST_API_TOKENS
]
if not settings.RAZORPAY_WEBHOOK_SECRET:
    settings.RAZORPAY_WEBHOOK_SECRET = "test_webhook_secret_key"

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


def _validate_test_database_url(
    db_url: str,
    *,
    sqlite_root: Path,
    postgres_explicit: bool,
) -> str:
    try:
        parsed = make_url(db_url)
    except Exception as exc:
        raise pytest.UsageError("Invalid test database URL; refusing destructive test setup.") from exc

    if parsed.drivername.startswith("sqlite"):
        if parsed.database in (None, "", ":memory:") or parsed.query:
            raise pytest.UsageError("Tests require a temporary file-backed SQLite database URL.")
        database_path = Path(parsed.database).resolve()
        allowed_root = sqlite_root.resolve()
        if not database_path.is_relative_to(allowed_root):
            raise pytest.UsageError(
                "SQLite test database must be inside pytest's temporary directory; "
                "persistent database paths are refused."
            )
        return db_url

    if parsed.drivername != "postgresql+asyncpg" or not postgres_explicit:
        raise pytest.UsageError(
            "PostgreSQL test URLs require --postgres and POSTGRES_TEST_DATABASE_URL; "
            "other database URLs are refused."
        )
    if not parsed.database or not re.search(r"(?:^|[_-])test(?:$|[_-])", parsed.database, re.IGNORECASE):
        raise pytest.UsageError("PostgreSQL test database name must contain a distinct 'test' component.")
    if os.environ.get("POSTGRES_TEST_DATABASE_ALLOW_TRUNCATE") != "YES":
        raise pytest.UsageError(
            "Set POSTGRES_TEST_DATABASE_ALLOW_TRUNCATE=YES to explicitly authorize destructive PostgreSQL test setup."
        )
    production = make_url(settings.DATABASE_URL)
    if parsed.database == production.database:
        raise pytest.UsageError(
            "PostgreSQL test database name matches DATABASE_URL; refusing destructive test setup."
        )
    return db_url


@pytest.fixture(scope="session")
def test_database_url(
    pytestconfig: pytest.Config,
    tmp_path_factory: pytest.TempPathFactory,
) -> str:
    sqlite_root = tmp_path_factory.getbasetemp()
    if pytestconfig.getoption("--postgres", default=False):
        if os.environ.get("TEST_DATABASE_URL"):
            raise pytest.UsageError("Use POSTGRES_TEST_DATABASE_URL, not TEST_DATABASE_URL, with --postgres.")
        postgres_url = os.environ.get("POSTGRES_TEST_DATABASE_URL")
        if not postgres_url:
            raise pytest.UsageError("--postgres requires an explicit POSTGRES_TEST_DATABASE_URL.")
        return _validate_test_database_url(
            postgres_url,
            sqlite_root=sqlite_root,
            postgres_explicit=True,
        )

    explicit_url = os.environ.get("TEST_DATABASE_URL")
    if explicit_url:
        return _validate_test_database_url(
            explicit_url,
            sqlite_root=sqlite_root,
            postgres_explicit=False,
        )

    isolated_path = tmp_path_factory.mktemp("recongrid-test-db") / "backend.sqlite"
    temporary_url = URL.create("sqlite+aiosqlite", database=str(isolated_path)).render_as_string(hide_password=False)
    return _validate_test_database_url(
        temporary_url,
        sqlite_root=sqlite_root,
        postgres_explicit=False,
    )


def get_engine_args_for_url(db_url: str) -> dict:
    args = dict(engine_args)
    if db_url.startswith("sqlite"):
        args["connect_args"] = {"check_same_thread": False}
    else:
        args.pop("connect_args", None)
    return args


@pytest.fixture(autouse=True)
async def setup_test_database(
    test_database_url: str,
    monkeypatch: pytest.MonkeyPatch,
):
    test_db_url = test_database_url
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
                    "processed_webhook_events, reconciliation_actor_attributions, "
                    "reconciliation_attribution_checkpoints, razorpay_adjustments, "
                    "reconciliation_batches CASCADE;"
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
    app.dependency_overrides[get_mutation_db] = override_get_db
    yield
    app.dependency_overrides.clear()
    if test_db_url.startswith("sqlite"):
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


@pytest.fixture
async def db_session(test_database_url: str) -> AsyncGenerator[AsyncSession, None]:
    test_db_url = test_database_url
    curr_engine_args = get_engine_args_for_url(test_db_url)
    engine = create_async_engine(test_db_url, **curr_engine_args)
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with session_factory() as session:
        yield session
        await session.commit()
    await engine.dispose()
