import sys
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.core.config import Settings, get_settings
from app.main import create_app
from app.repositories.redis import RedisClient


class FakeRedis:
    instances = []

    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self.closed = False
        self.instances.append(self)

    def close(self) -> None:
        self.closed = True


def test_redis_client_reuses_one_pool_until_closed(monkeypatch) -> None:
    FakeRedis.instances = []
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
    redis_client = RedisClient(settings)

    first = redis_client.open()
    second = redis_client.open()

    assert first is second
    assert len(FakeRedis.instances) == 1
    assert first.kwargs == {
        "host": "redis.internal",
        "port": 6380,
        "password": "secret",
        "db": 4,
        "socket_connect_timeout": 0.5,
        "socket_timeout": 3.0,
        "ssl": True,
        "decode_responses": True,
    }

    redis_client.close()
    assert first.closed is True


def test_app_lifespan_opens_and_closes_shared_redis_client(monkeypatch) -> None:
    FakeRedis.instances = []
    monkeypatch.setitem(sys.modules, "redis", SimpleNamespace(Redis=FakeRedis))
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    monkeypatch.setenv("SEARCH_IDEMPOTENCY_REDIS_HOST", "redis.internal")
    get_settings.cache_clear()
    app = create_app()

    with TestClient(app):
        redis_client = app.state.search_idempotency_redis_client
        assert redis_client.raw_client is FakeRedis.instances[0]
        assert FakeRedis.instances[0].closed is False

    assert FakeRedis.instances[0].closed is True
