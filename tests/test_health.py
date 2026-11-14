import asyncio
import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from threading import Event

import httpx
import pytest
from fastapi.testclient import TestClient

import app.core.config as config
import app.main as main
from app import __version__
from app.core.config import get_settings
from app.main import create_app


@pytest.mark.parametrize("dependency", ["database", "redis"])
def test_slow_readiness_dependency_does_not_block_health(monkeypatch, dependency):
    health_completed = Event()
    health_completed_during_probe = []

    def probe():
        health_completed_during_probe.append(health_completed.wait(timeout=2))
        raise RuntimeError("dependency unavailable")

    class SlowDatabase:
        def connect(self): return probe()  # fmt: skip # noqa: E704

    class SlowRedis:
        def ping(self): return probe()  # fmt: skip # noqa: E704

    monkeypatch.setattr(config, "_file_env_values", lambda: {})
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    app = create_app()
    app.state.postgres_connection_factory = (
        SlowDatabase() if dependency == "database" else None
    )
    app.state.search_idempotency_redis_client = (
        SlowRedis() if dependency == "redis" else None
    )

    async def request_both():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:

            async def health():
                response = await client.get("/api/v1/health")
                health_completed.set()
                return response

            return await asyncio.gather(
                client.get("/api/v1/health/readiness"), health()
            )

    readiness, health = asyncio.run(request_both())

    assert health.status_code == 200
    assert readiness.status_code == 503
    assert readiness.json()[dependency] == "unreachable"
    assert health_completed_during_probe == [True]


def test_release_version_environment_overrides_the_source_default() -> None:
    environment = os.environ.copy()
    environment["RELEASE_VERSION"] = "0.1.0-beta.1"

    result = subprocess.run(
        [sys.executable, "-c", "from app import __version__; print(__version__)"],
        cwd=Path(__file__).parents[1],
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )

    assert result.stdout.strip() == "0.1.0-beta.1"


def test_root_returns_service_metadata() -> None:
    client = TestClient(create_app())

    response = client.get("/")

    assert response.status_code == 200
    assert response.json()["service"] == "Catch Next Moving API"
    assert response.json()["health"] == "/api/v1/health"
    assert response.json()["version"] == __version__
    assert client.app.version == __version__


def test_internal_service_does_not_emit_cors_headers() -> None:
    client = TestClient(create_app())

    response = client.options(
        "/api/v1/health",
        headers={
            "Origin": "https://browser.example",
            "Access-Control-Request-Method": "GET",
        },
    )

    assert "access-control-allow-origin" not in response.headers
    assert "access-control-allow-credentials" not in response.headers


def test_health_check_returns_ok() -> None:
    client = TestClient(create_app())

    response = client.get("/api/v1/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "service": "Catch Next Moving API",
        "environment": "local",
        "version": "0.1.0",
    }


def test_readiness_returns_ok_when_database_is_not_configured(monkeypatch) -> None:
    monkeypatch.setattr(config, "_file_env_values", lambda: {})
    monkeypatch.delenv("SEARCH_DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("DB_LOCAL_URL", raising=False)
    monkeypatch.delenv("DB_PROD_URL", raising=False)
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.get("/api/v1/health/readiness")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "service": "Catch Next Moving API",
        "version": "0.1.0",
        "database": "not_configured",
        "redis": "not_configured",
    }


def test_readiness_returns_503_when_database_is_unreachable(monkeypatch) -> None:
    class FailingConnectionFactory:
        def connect(self):
            raise RuntimeError("database unavailable")

    monkeypatch.setattr(config, "_file_env_values", lambda: {})
    monkeypatch.setenv("SEARCH_DATABASE_URL", "postgresql://localhost:5432/search")
    get_settings.cache_clear()
    app = create_app()
    app.state.postgres_connection_factory = FailingConnectionFactory()
    client = TestClient(app)

    response = client.get("/api/v1/health/readiness")

    assert response.status_code == 503
    assert response.json() == {
        "status": "failed",
        "service": "Catch Next Moving API",
        "version": "0.1.0",
        "database": "unreachable",
        "redis": "not_configured",
    }


def test_readiness_uses_the_app_scoped_database_pool(monkeypatch) -> None:
    class Result:
        def fetchone(self):
            return (1,)

    class ReadyConnection:
        def execute(self, query):
            assert query == "select 1"
            return Result()

    class ReadyConnectionFactory:
        @contextmanager
        def connect(self):
            yield ReadyConnection()

    monkeypatch.setattr(config, "_file_env_values", lambda: {})
    monkeypatch.setenv("SEARCH_DATABASE_URL", "postgresql://localhost:5432/search")
    get_settings.cache_clear()
    app = create_app()
    expected_factory = ReadyConnectionFactory()
    app.state.postgres_connection_factory = expected_factory
    client = TestClient(app)

    response = client.get("/api/v1/health/readiness")

    assert response.status_code == 200
    assert response.json()["database"] == "ok"
    assert app.state.postgres_connection_factory is expected_factory


def test_fastapi_lifespan_opens_and_closes_app_scoped_database_pool(
    monkeypatch,
) -> None:
    class ManagedConnectionFactory:
        def __init__(self, settings) -> None:
            self.settings = settings
            self.opened = False
            self.closed = False

        def open(self) -> None:
            self.opened = True

        def close(self) -> None:
            self.closed = True

    monkeypatch.setattr(config, "_file_env_values", lambda: {})
    monkeypatch.setenv("SEARCH_DATABASE_URL", "postgresql://localhost:5432/search")
    monkeypatch.setattr(main, "PostgresConnectionFactory", ManagedConnectionFactory)
    get_settings.cache_clear()
    app = create_app()
    managed_factory = app.state.postgres_connection_factory

    with TestClient(app):
        assert managed_factory.opened is True
        assert managed_factory.closed is False

    assert managed_factory.closed is True


def test_readiness_returns_503_when_configured_redis_is_unreachable(
    monkeypatch,
) -> None:
    class FailingRedisClient:
        def ping(self) -> bool:
            raise RuntimeError("redis unavailable")

    monkeypatch.setattr(config, "_file_env_values", lambda: {})
    monkeypatch.setenv("SEARCH_IDEMPOTENCY_REDIS_HOST", "redis.test")
    get_settings.cache_clear()
    app = create_app()
    app.state.search_idempotency_redis_client = FailingRedisClient()
    client = TestClient(app)

    response = client.get("/api/v1/health/readiness")

    assert response.status_code == 503
    assert response.json() == {
        "status": "failed",
        "service": "Catch Next Moving API",
        "version": "0.1.0",
        "database": "not_configured",
        "redis": "unreachable",
    }


def test_readiness_returns_ok_when_configured_redis_responds(monkeypatch) -> None:
    class ReadyRedisClient:
        def ping(self) -> bool:
            return True

    monkeypatch.setattr(config, "_file_env_values", lambda: {})
    monkeypatch.setenv("SEARCH_IDEMPOTENCY_REDIS_HOST", "redis.test")
    get_settings.cache_clear()
    app = create_app()
    app.state.search_idempotency_redis_client = ReadyRedisClient()
    client = TestClient(app)

    response = client.get("/api/v1/health/readiness")

    assert response.status_code == 200
    assert response.json()["redis"] == "ok"
