from contextlib import contextmanager
from datetime import datetime, timezone

import pytest

from app.adapters.postgres import PostgresConnectionFactory
from app.core.config import Settings
from app.core.deadline import search_operation_deadline
from app.market_data.adapters.postgres_candles import PostgresMarketDataRepository
from app.shared.enums import CandleInterval
from app.shared.external_io import (
    RepositoryInvalidResponse,
    RepositoryResultLimitExceeded,
    RepositoryTimeout,
)


class FakeConnection:
    def __init__(self, rows=None) -> None:
        self.rows = rows or []
        self.closed = False
        self.sql = None
        self.params = None
        self.executions = []

    def execute(self, sql, params=None):
        self.sql = sql
        self.params = params
        self.executions.append((sql, params))
        return self

    def fetchall(self):
        return self.rows

    def close(self) -> None:
        self.closed = True


class FakeDatabaseError(Exception):
    def __init__(self, message: str, sqlstate: str | None = None) -> None:
        super().__init__(message)
        self.sqlstate = sqlstate


class FakePoolTimeout(Exception):
    pass


class FakePool:
    instances = []

    def __init__(self, conninfo, **kwargs) -> None:
        self.conninfo = conninfo
        self.kwargs = kwargs
        self.connection_instance = FakeConnection()
        self.open_calls = []
        self.connection_timeouts = []
        self.close_timeouts = []
        self.__class__.instances.append(self)

    def open(self, *, wait) -> None:
        self.open_calls.append(wait)

    @contextmanager
    def connection(self, *, timeout):
        self.connection_timeouts.append(timeout)
        yield self.connection_instance

    def close(self, *, timeout) -> None:
        self.close_timeouts.append(timeout)


def test_postgres_connection_uses_remaining_deadline_and_read_only_statement_timeout() -> (
    None
):
    captured = {}
    connection = FakeConnection()

    def connector(database_url, **kwargs):
        captured["database_url"] = database_url
        captured.update(kwargs)
        return connection

    settings = Settings(
        database_url="postgresql://localhost/search",
        database_connect_timeout_seconds=5,
        database_statement_timeout_seconds=20,
    )
    factory = PostgresConnectionFactory(
        settings,
        connector=connector,
        database_error_type=FakeDatabaseError,
    )

    with search_operation_deadline(3, request_id="req-db-timeout"):
        with factory.connect() as opened:
            assert opened.raw_connection is connection
            opened.execute("select 1")

    assert captured["database_url"] == "postgresql://localhost/search"
    assert 1 <= captured["connect_timeout"] <= 3
    assert "default_transaction_read_only=on" in captured["options"]
    statement_timeout = int(
        captured["options"].split("statement_timeout=")[1].split()[0]
    )
    assert 1 <= statement_timeout <= 3000
    assert connection.executions[0][0].startswith("select set_config")
    assert connection.executions[1] == ("select 1", None)
    assert connection.closed is True


def test_postgres_statement_timeout_is_translated() -> None:
    factory = PostgresConnectionFactory(
        Settings(database_url="postgresql://localhost/search"),
        connector=lambda *_args, **_kwargs: FakeConnection(),
        database_error_type=FakeDatabaseError,
    )

    with pytest.raises(RepositoryTimeout, match="statement timed out"):
        with factory.connect():
            raise FakeDatabaseError("canceling statement", sqlstate="57014")


def test_postgres_factory_does_not_hide_unexpected_programming_errors() -> None:
    factory = PostgresConnectionFactory(
        Settings(database_url="postgresql://localhost/search"),
        connector=lambda *_args, **_kwargs: FakeConnection(),
    )

    with pytest.raises(RuntimeError, match="programming bug"):
        with factory.connect():
            raise RuntimeError("programming bug")


def test_postgres_pool_is_opened_once_reused_and_closed() -> None:
    FakePool.instances.clear()
    settings = Settings(
        database_url="postgresql://localhost/search",
        database_pool_min_size=2,
        database_pool_max_size=6,
        database_pool_acquire_timeout_seconds=4,
    )
    factory = PostgresConnectionFactory(
        settings,
        pool_factory=FakePool,
        database_error_type=FakeDatabaseError,
        pool_timeout_type=FakePoolTimeout,
    )

    first_pool = factory.open()
    assert factory.open() is first_pool
    with factory.connect() as connection:
        connection.execute("select 1")
    with factory.connect():
        pass
    factory.close()

    assert len(FakePool.instances) == 1
    pool = FakePool.instances[0]
    assert pool.conninfo == "postgresql://localhost/search"
    assert pool.kwargs["min_size"] == 2
    assert pool.kwargs["max_size"] == 6
    assert pool.kwargs["timeout"] == 4
    assert pool.kwargs["open"] is False
    assert pool.open_calls == [False]
    assert len(pool.connection_timeouts) == 2
    assert all(0 < timeout <= 4 for timeout in pool.connection_timeouts)
    assert pool.connection_instance.closed is False
    assert pool.close_timeouts == [settings.database_connect_timeout_seconds]


def test_postgres_pool_acquisition_timeout_is_translated() -> None:
    class TimingOutPool(FakePool):
        @contextmanager
        def connection(self, *, timeout):
            del timeout
            raise FakePoolTimeout("pool exhausted")
            yield

    factory = PostgresConnectionFactory(
        Settings(database_url="postgresql://localhost/search"),
        pool_factory=TimingOutPool,
        database_error_type=FakeDatabaseError,
        pool_timeout_type=FakePoolTimeout,
    )

    with pytest.raises(RepositoryTimeout, match="pool acquisition timed out"):
        with factory.connect():
            pass


def test_market_data_query_rejects_source_candle_limit_overflow() -> None:
    connection = FakeConnection(rows=[{}] * 145)

    class FakeConnectionFactory:
        settings = Settings(
            database_url="postgresql://localhost/search",
            database_max_source_candles=144,
        )

        @contextmanager
        def connect(self):
            yield connection

    repository = PostgresMarketDataRepository(FakeConnectionFactory())

    with pytest.raises(
        RepositoryResultLimitExceeded, match="DATABASE_MAX_SOURCE_CANDLES"
    ):
        repository.get_candles(
            symbol="BTCUSDT",
            interval=CandleInterval.ONE_HOUR,
            start_time=datetime(2024, 1, 1, tzinfo=timezone.utc),
            end_time=datetime(2024, 2, 1, tzinfo=timezone.utc),
            exchange="BINANCE",
            market_type="SPOT",
        )

    assert "limit %s" in connection.sql.lower()
    assert connection.params[:3] == ("BTCUSDT", "SPOT", "BINANCE")
    assert connection.params[-1] == 145


def test_market_data_query_rejects_invalid_candle_rows() -> None:
    opened = datetime(2024, 1, 1, tzinfo=timezone.utc)
    connection = FakeConnection(
        rows=[
            {
                "open_time": opened,
                "close_time": opened.replace(hour=1),
                "open_price": 100,
                "high_price": None,
                "low_price": 99,
                "close_price": 100,
                "volume": 10,
                "quote_asset_volume": 1000,
            }
        ]
    )

    class FakeConnectionFactory:
        settings = Settings(database_url="postgresql://localhost/search")

        @contextmanager
        def connect(self):
            yield connection

    repository = PostgresMarketDataRepository(FakeConnectionFactory())

    with pytest.raises(RepositoryInvalidResponse, match="invalid candle row"):
        repository.get_candles(
            symbol="BTCUSDT",
            interval=CandleInterval.ONE_HOUR,
            start_time=opened,
            end_time=opened.replace(day=2),
            exchange="BINANCE",
            market_type="SPOT",
        )


def test_market_data_query_requires_and_filters_resolved_market_identity() -> None:
    connection = FakeConnection()

    class FakeConnectionFactory:
        settings = Settings(database_url="postgresql://localhost/search")

        @contextmanager
        def connect(self):
            yield connection

    repository = PostgresMarketDataRepository(FakeConnectionFactory())
    start_time = datetime(2024, 1, 1, tzinfo=timezone.utc)
    end_time = datetime(2024, 1, 2, tzinfo=timezone.utc)

    assert (
        repository.get_candles(
            symbol="BTCUSDT",
            interval=CandleInterval.ONE_HOUR,
            start_time=start_time,
            end_time=end_time,
        )
        == []
    )
    assert connection.executions == []

    assert (
        repository.get_candles(
            symbol="BTCUSDT",
            interval=CandleInterval.ONE_HOUR,
            start_time=start_time,
            end_time=end_time,
            exchange="BINANCE",
            market_type="SPOT",
        )
        == []
    )
    assert "to_jsonb(market_symbol) ->> 'market_type'" in connection.sql
    assert "to_jsonb(market_symbol) ->> 'exchange'" in connection.sql
    assert connection.params[:3] == ("BTCUSDT", "SPOT", "BINANCE")
