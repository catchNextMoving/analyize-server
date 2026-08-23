import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from math import ceil
from time import perf_counter
from typing import Any

from app.core.config import Settings
from app.core.deadline import (
    SearchDeadlineExceeded,
    current_request_id,
    remaining_timeout_seconds,
)
from app.external_io import RepositoryTimeout, RepositoryUnavailable


logger = logging.getLogger(__name__)
DatabaseErrorType = type[BaseException] | tuple[type[BaseException], ...]


class DeadlineConnection:
    """Refreshes PostgreSQL statement_timeout from the remaining search budget."""

    def __init__(self, connection: Any, max_statement_timeout_seconds: float) -> None:
        self.raw_connection = connection
        self.max_statement_timeout_seconds = max_statement_timeout_seconds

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
        row_factory: Any | None = None,
        database_error_type: DatabaseErrorType | None = None,
    ) -> None:
        if not settings.database_url:
            raise ValueError("database_url is required for postgres repositories")
        self.settings = settings
        self._connector = connector
        self._row_factory = row_factory
        self._database_error_type = database_error_type

    @contextmanager
    def connect(self) -> Iterator[Any]:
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
            try:
                yield DeadlineConnection(
                    connection,
                    self.settings.database_statement_timeout_seconds,
                )
            except database_error_type as exc:
                self._raise_database_error(exc, started_at)
        except SearchDeadlineExceeded as exc:
            self._log_failure("deadline_exhausted", started_at)
            raise RepositoryTimeout("postgres operation exceeded the search time budget") from exc
        except database_error_type as exc:
            self._raise_database_error(exc, started_at)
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
            raise RepositoryUnavailable("psycopg is required for postgres repositories") from exc
        return psycopg.connect, dict_row, psycopg.Error

    def _raise_database_error(self, exc: BaseException, started_at: float) -> None:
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
