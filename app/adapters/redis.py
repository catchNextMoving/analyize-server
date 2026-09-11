from threading import Lock
from typing import Any

from app.core.config import Settings
from app.core.deadline import remaining_timeout_seconds
from app.core.monitoring import observed_stage
from app.shared.external_io import RepositoryUnavailable


class RedisClient:
    def __init__(self, settings: Settings) -> None:
        if not settings.search_idempotency_redis_host:
            raise ValueError(
                "search_idempotency_redis_host is required for Redis connections"
            )
        self.settings = settings
        self._client: Any | None = None
        self._lock = Lock()

    def open(self) -> Any:
        if self._client is not None:
            return self._client
        with self._lock:
            if self._client is None:
                self._client = self._create_client()
        return self._client

    def close(self) -> None:
        with self._lock:
            client, self._client = self._client, None
        if client is not None:
            client.close()

    @observed_stage("redis_eval")
    def eval(self, script: str, key_count: int, key: str, *args: str) -> Any:
        remaining_timeout_seconds(
            self.settings.search_idempotency_redis_command_timeout_seconds
        )
        return self.open().eval(script, key_count, key, *args)

    @property
    def raw_client(self) -> Any:
        return self.open()

    def ping(self) -> bool:
        return bool(self.open().ping())

    def _create_client(self) -> Any:
        try:
            from redis import Redis
        except ImportError as exc:
            raise RepositoryUnavailable(
                "redis package is required for Redis connections"
            ) from exc

        return Redis(
            host=self.settings.search_idempotency_redis_host,
            port=self.settings.search_idempotency_redis_port,
            password=self.settings.search_idempotency_redis_password,
            db=self.settings.search_idempotency_redis_database,
            socket_connect_timeout=self.settings.search_idempotency_redis_connect_timeout_seconds,
            socket_timeout=self.settings.search_idempotency_redis_command_timeout_seconds,
            ssl=self.settings.search_idempotency_redis_ssl_enabled,
            decode_responses=True,
        )
