from contextlib import contextmanager
from datetime import datetime, timezone

import pytest

from app.core.config import Settings
from app.core.deadline import search_operation_deadline
from app.domain.enums import CandleInterval
from app.external_io import RepositoryResultLimitExceeded, RepositoryTimeout
from app.repositories.market_data import PostgresMarketDataRepository
from app.repositories.postgres import PostgresConnectionFactory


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


def test_postgres_connection_uses_remaining_deadline_and_read_only_statement_timeout() -> None:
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
    statement_timeout = int(captured["options"].split("statement_timeout=")[1].split()[0])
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

    with pytest.raises(RepositoryResultLimitExceeded, match="DATABASE_MAX_SOURCE_CANDLES"):
        repository.get_candles(
            symbol="BTCUSDT",
            interval=CandleInterval.ONE_HOUR,
            start_time=datetime(2024, 1, 1, tzinfo=timezone.utc),
            end_time=datetime(2024, 2, 1, tzinfo=timezone.utc),
        )

    assert "limit %s" in connection.sql.lower()
    assert connection.params[-1] == 145
