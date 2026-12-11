"""Guards for destructive test-database setup."""

from pathlib import Path

import pytest
from sqlalchemy.engine import URL

from app.core.config import settings
from tests.conftest import _validate_test_database_url


def test_temporary_sqlite_database_url_is_allowed(tmp_path: Path):
    database_path = tmp_path / "run" / "test.sqlite"
    database_path.parent.mkdir()
    url = URL.create("sqlite+aiosqlite", database=str(database_path)).render_as_string(hide_password=False)

    assert (
        _validate_test_database_url(
            url,
            sqlite_root=tmp_path,
            postgres_explicit=False,
        )
        == url
    )


def test_persistent_sqlite_database_url_is_rejected(tmp_path: Path):
    url = URL.create("sqlite+aiosqlite", database=str(tmp_path.parent / "test_recongrid.db")).render_as_string(
        hide_password=False
    )

    with pytest.raises(pytest.UsageError, match="temporary directory"):
        _validate_test_database_url(
            url,
            sqlite_root=tmp_path,
            postgres_explicit=False,
        )


def test_postgres_url_requires_explicit_test_database(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("POSTGRES_TEST_DATABASE_ALLOW_TRUNCATE", "YES")

    with pytest.raises(pytest.UsageError, match="distinct 'test' component"):
        _validate_test_database_url(
            "postgresql+asyncpg://user:pass@127.0.0.1:5432/recongrid",
            sqlite_root=Path.cwd(),
            postgres_explicit=True,
        )


def test_postgres_url_cannot_target_production_database_through_another_host(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("POSTGRES_TEST_DATABASE_ALLOW_TRUNCATE", "YES")
    monkeypatch.setattr(
        settings,
        "DATABASE_URL",
        "postgresql+asyncpg://production:secret@db.example.test/recongrid_test",
    )

    with pytest.raises(pytest.UsageError, match="matches DATABASE_URL"):
        _validate_test_database_url(
            "postgresql+asyncpg://test:secret@db-alias.example.test/recongrid_test",
            sqlite_root=Path.cwd(),
            postgres_explicit=True,
        )
