import os
from unittest.mock import Mock

import psycopg
import pytest
from psycopg.rows import dict_row

from app.adapters.postgres import PostgresConnectionFactory
from app.core.config import Settings
from app.market_data.adapters.postgres_symbols import PostgresMarketSymbolRepository
from app.market_data.resolver import MarketSymbolResolver
from app.shared.enums import ProductForm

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


def test_exact_image_lookup_checks_all_venues_before_accepting_a_match():
    settings = _postgres_settings()
    with psycopg.connect(
        settings.database_url,
        user=settings.database_username,
        password=settings.database_password,
        row_factory=dict_row,
    ) as connection:
        connection.execute(
            "create temporary table market_symbol (id int, symbol text, exchange text, "
            "market_type text, asset_class text, status text)"
        )
        connection.execute("set local search_path to pg_temp")
        connection.execute(
            "insert into market_symbol "
            "select i, 'MAGMAUSDT', 'VENUE' || i, 'USD_M_FUTURES', 'crypto', 'TRADING' "
            "from generate_series(1, 9) i"
        )
        connection.execute(
            "insert into market_symbol values "
            "(10, 'MAGMAUSDT', 'BINANCE', 'SPOT', 'crypto', 'TRADING'), "
            "(11, 'MAGMAUSDT', 'BYBIT', 'SPOT', 'crypto', 'UNKNOWN'), "
            "(12, 'MAGMAUSDT', 'OTHER', 'SPOT', 'equity', 'TRADING')"
        )
        factory = Mock(spec=PostgresConnectionFactory)
        factory.run_read.side_effect = lambda read, **kwargs: read(connection)
        resolver = MarketSymbolResolver(PostgresMarketSymbolRepository(factory))
        assert (
            resolver.resolve_unique_image_listing(
                "magma/usdt", product_form=ProductForm.CASH
            )
            is None
        )
        connection.execute("update market_symbol set status = 'DELISTED' where id = 11")
        listing = resolver.resolve_unique_image_listing(
            "magma/usdt", product_form=ProductForm.CASH
        )
        assert listing and listing.listing_id == "binance-spot-magmausdt"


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


def test_postgres_pool_replaces_server_terminated_idle_connection() -> None:
    settings = _postgres_settings()
    factory = PostgresConnectionFactory(settings)
    try:
        with factory.connect() as connection:
            backend_pid = connection.execute(
                "select pg_backend_pid() as backend_pid"
            ).fetchone()["backend_pid"]

        with psycopg.connect(
            settings.database_url,
            user=settings.database_username,
            password=settings.database_password,
        ) as administrator:
            terminated = administrator.execute(
                "select pg_terminate_backend(%s)",
                (backend_pid,),
            ).fetchone()[0]
        assert terminated is True

        row = factory.run_read(
            lambda connection: connection.execute(
                "select pg_backend_pid() as backend_pid"
            ).fetchone(),
            operation_name="candidate_search",
        )

        assert row["backend_pid"] != backend_pid
    finally:
        factory.close()
