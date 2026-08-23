import sys
from types import SimpleNamespace

from app.core.config import Settings
from app.repositories.redis import RedisConnectionFactory


def test_redis_connection_factory_uses_dedicated_search_runtime_settings(monkeypatch) -> None:
    calls = []

    class FakeRedis:
        def __init__(self, **kwargs) -> None:
            calls.append(kwargs)
            self.closed = False

        def close(self) -> None:
            self.closed = True

    monkeypatch.setitem(sys.modules, "redis", SimpleNamespace(Redis=FakeRedis))
    settings = Settings(
        search_idempotency_redis_host="redis.internal",
        search_idempotency_redis_port=6380,
        search_idempotency_redis_password="secret",
        search_idempotency_redis_database=4,
        search_idempotency_redis_connect_timeout_seconds=0.5,
        search_idempotency_redis_command_timeout_seconds=3.0,
        search_idempotency_redis_ssl_enabled=True,
    )

    with RedisConnectionFactory(settings).connect() as client:
        assert client.closed is False

    assert client.closed is True
    assert calls == [
        {
            "host": "redis.internal",
            "port": 6380,
            "password": "secret",
            "db": 4,
            "socket_connect_timeout": 0.5,
            "socket_timeout": 3.0,
            "ssl": True,
            "decode_responses": True,
        }
    ]
