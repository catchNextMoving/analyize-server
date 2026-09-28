import io
import json
import logging
from contextlib import contextmanager
from datetime import datetime, timezone

import pytest

import app.adapters.postgres as postgres_module
from app.adapters.postgres import PostgresConnectionFactory
from app.core.config import Settings
from app.core.deadline import search_operation_deadline
from app.core.monitoring import SearchMonitoring, monitoring_scope
from app.core.monitoring_logging import MonitoringJsonFormatter
from app.market_data.adapters.postgres_candles import PostgresMarketDataRepository
from app.shared.enums import CandleInterval
from app.shared.external_io import (
    RepositoryInvalidResponse,
    RepositoryResultLimitExceeded,
    RepositoryTimeout,
    RepositoryUnavailable,
)


class FakeConnection:
    def __init__(self, rows=None) -> None:
        self.rows = rows or []
        self.closed = False
        self.sql = None
        self.params = None
        self.executions = []
        self.check_error = None
        self.check_calls = 0

    def execute(self, sql, params=None):
        self.sql = sql
        self.params = params
        self.executions.append((sql, params))
        return self

    def fetchall(self):
        return self.rows

    def close(self) -> None:
        self.closed = True

    def check(self) -> None:
        self.check_calls += 1
        if self.check_error is not None:
            raise self.check_error


class FailingQueryConnection(FakeConnection):
    def __init__(self, error: BaseException) -> None:
        super().__init__()
        self.error = error

    def execute(self, sql, params=None):
        if str(sql).startswith("select set_config"):
            return super().execute(sql, params)
        self.sql = sql
        self.params = params
        self.executions.append((sql, params))
        raise self.error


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

    @staticmethod
    def check_connection(connection) -> None:
        connection.check()

    @contextmanager
    def connection(self, *, timeout):
        self.connection_timeouts.append(timeout)
        self.kwargs["check"](self.connection_instance)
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
    assert pool.kwargs["check"] is FakePool.check_connection
    assert pool.open_calls == [False]
    assert len(pool.connection_timeouts) == 2
    assert all(0 < timeout <= 4 for timeout in pool.connection_timeouts)
    assert pool.connection_instance.closed is False
    assert pool.close_timeouts == [settings.database_connect_timeout_seconds]


def test_postgres_pool_check_discards_stale_connection_before_checkout() -> None:
    class RestartAwarePool(FakePool):
        def __init__(self, conninfo, **kwargs) -> None:
            super().__init__(conninfo, **kwargs)
            stale = FakeConnection()
            stale.check_error = FakeDatabaseError(
                "terminating connection due to administrator command",
                sqlstate="57P01",
            )
            self.connections = [stale, FakeConnection(rows=[{"value": 1}])]
            self.discarded = []

        @contextmanager
        def connection(self, *, timeout):
            self.connection_timeouts.append(timeout)
            while self.connections:
                connection = self.connections.pop(0)
                try:
                    self.kwargs["check"](connection)
                except FakeDatabaseError:
                    connection.close()
                    self.discarded.append(connection)
                    continue
                self.connection_instance = connection
                yield connection
                return
            raise FakePoolTimeout("no healthy connection")

    factory = PostgresConnectionFactory(
        Settings(database_url="postgresql://localhost/search"),
        pool_factory=RestartAwarePool,
        database_error_type=FakeDatabaseError,
        pool_timeout_type=FakePoolTimeout,
    )

    rows = factory.run_read(
        lambda connection: connection.execute("select 1 as value").fetchall(),
        operation_name="stale_connection_regression",
    )

    pool = RestartAwarePool.instances[-1]
    assert rows == [{"value": 1}]
    assert len(pool.discarded) == 1
    assert pool.discarded[0].closed is True
    assert pool.discarded[0].check_calls == 1
    assert pool.connection_instance.check_calls == 1


def test_postgres_read_reconnects_once_after_admin_shutdown() -> None:
    connections = iter(
        [
            FailingQueryConnection(
                FakeDatabaseError("administrator shutdown", sqlstate="57P01")
            ),
            FakeConnection(rows=[{"value": 1}]),
        ]
    )
    opened = []

    def connector(*_args, **_kwargs):
        connection = next(connections)
        opened.append(connection)
        return connection

    factory = PostgresConnectionFactory(
        Settings(database_url="postgresql://localhost/search"),
        connector=connector,
        database_error_type=FakeDatabaseError,
    )

    rows = factory.run_read(
        lambda connection: connection.execute("select 1 as value").fetchall(),
        operation_name="admin_shutdown_regression",
    )

    assert rows == [{"value": 1}]
    assert len(opened) == 2
    assert all(connection.closed for connection in opened)


def test_postgres_read_does_not_retry_non_connection_database_error() -> None:
    opened = []

    def connector(*_args, **_kwargs):
        connection = FailingQueryConnection(
            FakeDatabaseError("undefined table", sqlstate="42P01")
        )
        opened.append(connection)
        return connection

    factory = PostgresConnectionFactory(
        Settings(database_url="postgresql://localhost/search"),
        connector=connector,
        database_error_type=FakeDatabaseError,
    )

    with pytest.raises(RepositoryUnavailable, match="postgres operation failed"):
        factory.run_read(
            lambda connection: connection.execute("select * from missing"),
            operation_name="permanent_error_regression",
        )

    assert len(opened) == 1


def test_postgres_read_does_not_retry_statement_timeout() -> None:
    opened = []

    def connector(*_args, **_kwargs):
        connection = FailingQueryConnection(
            FakeDatabaseError("canceling statement", sqlstate="57014")
        )
        opened.append(connection)
        return connection

    factory = PostgresConnectionFactory(
        Settings(database_url="postgresql://localhost/search"),
        connector=connector,
        database_error_type=FakeDatabaseError,
    )

    with pytest.raises(RepositoryTimeout, match="statement timed out"):
        factory.run_read(
            lambda connection: connection.execute("select pg_sleep(30)"),
            operation_name="statement_timeout_regression",
        )

    assert len(opened) == 1


def test_postgres_read_retries_network_error_without_sqlstate() -> None:
    connections = iter(
        [
            FailingQueryConnection(FakeDatabaseError("connection reset by peer")),
            FakeConnection(rows=[{"value": 1}]),
        ]
    )
    opened = []

    def connector(*_args, **_kwargs):
        connection = next(connections)
        opened.append(connection)
        return connection

    factory = PostgresConnectionFactory(
        Settings(database_url="postgresql://localhost/search"),
        connector=connector,
        database_error_type=FakeDatabaseError,
        retryable_error_type=FakeDatabaseError,
    )

    rows = factory.run_read(
        lambda connection: connection.execute("select 1 as value").fetchall(),
        operation_name="network_failure_regression",
    )

    assert rows == [{"value": 1}]
    assert len(opened) == 2


def test_postgres_read_returns_structured_failure_when_retry_also_fails(
    caplog,
) -> None:
    opened = []

    def connector(*_args, **_kwargs):
        connection = FailingQueryConnection(
            FakeDatabaseError("administrator shutdown", sqlstate="57P01")
        )
        opened.append(connection)
        return connection

    factory = PostgresConnectionFactory(
        Settings(database_url="postgresql://localhost/search"),
        connector=connector,
        database_error_type=FakeDatabaseError,
    )
    monitoring = SearchMonitoring(Settings(search_repository_backend="memory"))
    caplog.set_level(logging.INFO, logger="app.adapters.postgres")

    with (
        monitoring_scope(monitoring),
        search_operation_deadline(3, request_id="req-retry-failed"),
        pytest.raises(RepositoryUnavailable, match="postgres operation failed"),
    ):
        factory.run_read(
            lambda connection: connection.execute("select 1"),
            operation_name="retry_failure_regression",
        )

    assert len(opened) == 2
    failure_records = [
        record
        for record in caplog.records
        if getattr(record, "outcome", None) == "failed"
    ]
    assert len(failure_records) == 1
    assert failure_records[0].request_id == "req-retry-failed"
    assert failure_records[0].error_type == "FakeDatabaseError"
    assert failure_records[0].retry_attempt == 1
    assert (
        monitoring.registry.get_sample_value(
            "search_postgres_connection_events_total",
            {
                "outcome": "failed",
                "error_type": "FakeDatabaseError",
                "retry_attempt": "1",
                "operation": "retry_failure_regression",
            },
        )
        == 1
    )


def test_postgres_read_does_not_retry_after_deadline_exhaustion(monkeypatch) -> None:
    timeout_calls = 0
    opened = []

    def remaining_timeout(_max_timeout):
        nonlocal timeout_calls
        timeout_calls += 1
        if timeout_calls == 3:
            raise postgres_module.SearchDeadlineExceeded("deadline exhausted")
        return 1.0

    def connector(*_args, **_kwargs):
        connection = FailingQueryConnection(
            FakeDatabaseError("administrator shutdown", sqlstate="57P01")
        )
        opened.append(connection)
        return connection

    monkeypatch.setattr(postgres_module, "remaining_timeout_seconds", remaining_timeout)
    factory = PostgresConnectionFactory(
        Settings(database_url="postgresql://localhost/search"),
        connector=connector,
        database_error_type=FakeDatabaseError,
    )

    with pytest.raises(RepositoryTimeout, match="search time budget"):
        factory.run_read(
            lambda connection: connection.execute("select 1"),
            operation_name="deadline_regression",
        )

    assert len(opened) == 1


def test_postgres_retry_events_include_request_error_and_attempt() -> None:
    connections = iter(
        [
            FailingQueryConnection(
                FakeDatabaseError("administrator shutdown", sqlstate="57P01")
            ),
            FakeConnection(rows=[{"value": 1}]),
        ]
    )
    monitoring = SearchMonitoring(
        Settings(search_repository_backend="memory", monitoring_json_logs=True)
    )
    output = io.StringIO()
    handler = logging.StreamHandler(output)
    handler.setFormatter(MonitoringJsonFormatter(monitoring))
    monitoring.logger.addHandler(handler)
    factory = PostgresConnectionFactory(
        Settings(database_url="postgresql://localhost/search"),
        connector=lambda *_args, **_kwargs: next(connections),
        database_error_type=FakeDatabaseError,
    )

    with (
        monitoring_scope(monitoring),
        search_operation_deadline(3, request_id="req-postgres-retry"),
    ):
        factory.run_read(
            lambda connection: connection.execute("select 1").fetchall(),
            operation_name="observable_read",
        )

    rows = [
        row
        for line in output.getvalue().splitlines()
        if (row := json.loads(line))["message"] == "postgres read connection event"
    ]
    assert [row["outcome"] for row in rows] == [
        "retrying",
        "succeeded_after_retry",
    ]
    assert all(
        row["request_id"] == "req-postgres-retry"
        and row["error_type"] == "FakeDatabaseError"
        and row["retry_attempt"] == 1
        and row["operation"] == "observable_read"
        for row in rows
    )
    assert (
        monitoring.registry.get_sample_value(
            "search_postgres_connection_events_total",
            {
                "outcome": "retrying",
                "error_type": "FakeDatabaseError",
                "retry_attempt": "1",
                "operation": "observable_read",
            },
        )
        == 1
    )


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

        def run_read(self, operation, *, operation_name):
            del operation_name
            return operation(connection)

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

        def run_read(self, operation, *, operation_name):
            del operation_name
            return operation(connection)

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

        def run_read(self, operation, *, operation_name):
            del operation_name
            return operation(connection)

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
