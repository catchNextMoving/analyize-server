import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from math import ceil
from threading import Lock
from time import perf_counter
from typing import Any

from app.core.config import Settings
from app.core.deadline import (
    SearchDeadlineExceeded,
    current_request_id,
    remaining_timeout_seconds,
)
from app.core.monitoring import observed_stage
from app.shared.external_io import RepositoryTimeout, RepositoryUnavailable

logger = logging.getLogger(__name__)
DatabaseErrorType = type[BaseException] | tuple[type[BaseException], ...]
PoolFactory = Callable[..., Any]


class DeadlineConnection:
    """Refreshes PostgreSQL statement_timeout from the remaining search budget."""

    def __init__(self, connection: Any, max_statement_timeout_seconds: float) -> None:
        self.raw_connection = connection
        self.max_statement_timeout_seconds = max_statement_timeout_seconds

    @observed_stage("postgres_execute")
    def execute(self, query: Any, params: Any | None = None) -> Any:
        timeout = remaining_timeout_seconds(self.max_statement_timeout_seconds)
        timeout_ms = max(1, int(timeout * 1000))
        self.raw_connection.execute(
            "select set_config('statement_timeout', %s, true)",
            (f"{timeout_ms}ms",),
        )
        if params is None:
            return self.raw_connection.execute(query)
        return self.raw_connection.execute(query, params)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.raw_connection, name)


class PostgresConnectionFactory:
    def __init__(
        self,
        settings: Settings,
        *,
        connector: Callable[..., Any] | None = None,
        pool_factory: PoolFactory | None = None,
        row_factory: Any | None = None,
        database_error_type: DatabaseErrorType | None = None,
        pool_timeout_type: type[BaseException] | None = None,
    ) -> None:
        if not settings.database_url:
            raise ValueError("database_url is required for postgres repositories")
        self.settings = settings
        self._connector = connector
        self._pool_factory = pool_factory
        self._row_factory = row_factory
        self._database_error_type = database_error_type
        self._pool_timeout_type = pool_timeout_type
        self._pool: Any | None = None
        self._pool_lock = Lock()

    def open(self) -> Any | None:
        if self._connector is not None:
            return None
        if self._pool is not None:
            return self._pool
        with self._pool_lock:
            if self._pool is None:
                pool_factory, row_factory, database_error_type, pool_timeout_type = (
                    self._pool_driver()
                )
                connect_kwargs: dict[str, Any] = {
                    "user": self.settings.database_username,
                    "password": self.settings.database_password,
                    "connect_timeout": self.settings.database_connect_timeout_seconds,
                    "options": (
                        f"-c statement_timeout="
                        f"{self.settings.database_statement_timeout_seconds * 1000} "
                        "-c default_transaction_read_only=on"
                    ),
                }
                if row_factory is not None:
                    connect_kwargs["row_factory"] = row_factory
                pool = pool_factory(
                    self.settings.database_url,
                    kwargs=connect_kwargs,
                    min_size=self.settings.database_pool_min_size,
                    max_size=self.settings.database_pool_max_size,
                    timeout=self.settings.database_pool_acquire_timeout_seconds,
                    open=False,
                    name="search-postgres",
                )
                pool.open(wait=False)
                self._database_error_type = database_error_type
                self._pool_timeout_type = pool_timeout_type
                self._pool = pool
        return self._pool

    def close(self) -> None:
        with self._pool_lock:
            pool, self._pool = self._pool, None
        if pool is not None:
            pool.close(timeout=self.settings.database_connect_timeout_seconds)

    @contextmanager
    def connect(self) -> Iterator[Any]:
        started_at = perf_counter()
        handled_error_types = self._handled_errors()
        try:
            if self._connector is not None:
                with self._direct_connection() as connection:
                    yield DeadlineConnection(
                        connection,
                        self.settings.database_statement_timeout_seconds,
                    )
            else:
                pool = self.open()
                assert pool is not None
                acquire_timeout = remaining_timeout_seconds(
                    self.settings.database_pool_acquire_timeout_seconds
                )
                with pool.connection(timeout=acquire_timeout) as connection:
                    yield DeadlineConnection(
                        connection,
                        self.settings.database_statement_timeout_seconds,
                    )
        except SearchDeadlineExceeded as exc:
            self._log_failure("deadline_exhausted", started_at)
            raise RepositoryTimeout(
                "postgres operation exceeded the search time budget"
            ) from exc
        except handled_error_types as exc:
            self._raise_database_error(exc, started_at)

    @contextmanager
    def _direct_connection(self) -> Iterator[Any]:
        connector, row_factory, database_error_type = self._driver()
        started_at = perf_counter()
        connection: Any | None = None
        try:
            connect_timeout = remaining_timeout_seconds(
                self.settings.database_connect_timeout_seconds
            )
            statement_timeout = remaining_timeout_seconds(
                self.settings.database_statement_timeout_seconds
            )
            connect_kwargs: dict[str, Any] = {
                "user": self.settings.database_username,
                "password": self.settings.database_password,
                "connect_timeout": max(1, ceil(connect_timeout)),
                "options": (
                    f"-c statement_timeout={max(1, int(statement_timeout * 1000))} "
                    "-c default_transaction_read_only=on"
                ),
            }
            if row_factory is not None:
                connect_kwargs["row_factory"] = row_factory
            connection = connector(self.settings.database_url, **connect_kwargs)
            yield connection
        finally:
            if connection is not None:
                try:
                    connection.close()
                except database_error_type as exc:
                    logger.warning(
                        "postgres connection close failed",
                        extra={
                            "request_id": current_request_id(),
                            "failure_stage": "postgres_close",
                            "error_type": type(exc).__name__,
                            "elapsed_ms": _elapsed_ms(started_at),
                        },
                    )

    def _database_errors(self) -> DatabaseErrorType:
        if self._database_error_type is not None:
            return self._database_error_type
        if self._connector is not None:
            return self._driver()[2]
        _, _, database_error_type, pool_timeout_type = self._pool_driver()
        self._pool_timeout_type = pool_timeout_type
        return database_error_type

    def _handled_errors(self) -> tuple[type[BaseException], ...]:
        database_error_type = self._database_errors()
        if isinstance(database_error_type, tuple):
            error_types = database_error_type
        else:
            error_types = (database_error_type,)
        if self._pool_timeout_type is not None:
            error_types = (*error_types, self._pool_timeout_type)
        return tuple(dict.fromkeys(error_types))

    def _driver(self) -> tuple[Callable[..., Any], Any | None, DatabaseErrorType]:
        if self._connector is not None:
            return (
                self._connector,
                self._row_factory,
                self._database_error_type or (),
            )
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:
            raise RepositoryUnavailable(
                "psycopg is required for postgres repositories"
            ) from exc
        return psycopg.connect, dict_row, psycopg.Error

    def _pool_driver(
        self,
    ) -> tuple[PoolFactory, Any | None, DatabaseErrorType, type[BaseException]]:
        if self._pool_factory is not None:
            return (
                self._pool_factory,
                self._row_factory,
                self._database_error_type or (),
                self._pool_timeout_type or TimeoutError,
            )
        try:
            import psycopg
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool, PoolTimeout
        except ImportError as exc:
            raise RepositoryUnavailable(
                "psycopg[pool] is required for postgres connection pooling"
            ) from exc
        return ConnectionPool, dict_row, psycopg.Error, PoolTimeout

    def _raise_database_error(self, exc: BaseException, started_at: float) -> None:
        if self._pool_timeout_type is not None and isinstance(
            exc,
            self._pool_timeout_type,
        ):
            self._log_failure("pool_acquire_timeout", started_at, exc)
            raise RepositoryTimeout(
                "postgres connection pool acquisition timed out"
            ) from exc
        if getattr(exc, "sqlstate", None) == "57014":
            self._log_failure("statement_timeout", started_at, exc)
            raise RepositoryTimeout("postgres statement timed out") from exc
        self._log_failure("operation_failed", started_at, exc)
        raise RepositoryUnavailable("postgres operation failed") from exc

    @staticmethod
    def _log_failure(
        reason: str,
        started_at: float,
        exc: BaseException | None = None,
    ) -> None:
        logger.warning(
            "postgres operation failed",
            extra={
                "request_id": current_request_id(),
                "failure_stage": "postgres",
                "failure_reason": reason,
                "error_type": type(exc).__name__ if exc is not None else None,
                "elapsed_ms": _elapsed_ms(started_at),
            },
        )


def _elapsed_ms(started_at: float) -> int:
    return round((perf_counter() - started_at) * 1000)
