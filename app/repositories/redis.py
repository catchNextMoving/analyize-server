from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from app.core.config import Settings


class RedisConnectionFactory:
    def __init__(self, settings: Settings) -> None:
        if not settings.search_idempotency_redis_host:
            raise ValueError("search_idempotency_redis_host is required for Redis connections")
        self.settings = settings

    @contextmanager
    def connect(self) -> Iterator[Any]:
        try:
            from redis import Redis
        except ImportError as exc:
            raise RuntimeError("redis is required for Redis connections") from exc

        client = Redis(
            host=self.settings.search_idempotency_redis_host,
            port=self.settings.search_idempotency_redis_port,
            password=self.settings.search_idempotency_redis_password,
            db=self.settings.search_idempotency_redis_database,
            socket_connect_timeout=self.settings.search_idempotency_redis_connect_timeout_seconds,
            socket_timeout=self.settings.search_idempotency_redis_command_timeout_seconds,
            ssl=self.settings.search_idempotency_redis_ssl_enabled,
            decode_responses=True,
        )
        try:
            yield client
        finally:
            client.close()
