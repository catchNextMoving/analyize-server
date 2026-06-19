from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from app.core.config import Settings


class PostgresConnectionFactory:
    def __init__(self, settings: Settings) -> None:
        if not settings.database_url:
            raise ValueError("database_url is required for postgres repositories")
        self.settings = settings

    @contextmanager
    def connect(self) -> Iterator[Any]:
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:
            raise RuntimeError("psycopg is required for postgres repositories") from exc

        connection = psycopg.connect(
            self.settings.database_url,
            user=self.settings.database_username,
            password=self.settings.database_password,
            connect_timeout=self.settings.database_connect_timeout_seconds,
            row_factory=dict_row,
        )
        try:
            yield connection
        finally:
            connection.close()
