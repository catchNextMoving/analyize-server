import os

import pytest

from app.core.config import Settings
from app.repositories.postgres import PostgresConnectionFactory

pytestmark = pytest.mark.integration


def _postgres_settings() -> Settings:
    database_url = os.getenv("TEST_DB_URL")
    if not database_url:
        pytest.skip("set TEST_DB_URL to run PostgreSQL integration tests")
    return Settings(
        database_url=database_url.removeprefix("jdbc:"),
        database_username=os.getenv("TEST_DB_USERNAME"),
        database_password=os.getenv("TEST_DB_PASSWORD"),
        database_pool_min_size=1,
        database_pool_max_size=2,
    )


def test_postgres_18_pool_is_reused_and_sessions_are_read_only() -> None:
    factory = PostgresConnectionFactory(_postgres_settings())
    try:
        pool = factory.open()
        assert pool is not None
        assert factory.open() is pool

        with factory.connect() as connection:
            row = connection.execute(
                "select current_setting('server_version_num')::int as version_num, "
                "current_setting('transaction_read_only') as read_only"
            ).fetchone()

        assert 180000 <= row["version_num"] < 190000
        assert row["read_only"] == "on"
    finally:
        factory.close()
