from fastapi.testclient import TestClient

import app.api.health as health
import app.core.config as config
from app.core.config import get_settings
from app.main import create_app


def test_root_returns_service_metadata() -> None:
    client = TestClient(create_app())

    response = client.get("/")

    assert response.status_code == 200
    assert response.json()["service"] == "Catch Next Moving API"
    assert response.json()["health"] == "/api/v1/health"


def test_health_check_returns_ok() -> None:
    client = TestClient(create_app())

    response = client.get("/api/v1/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "service": "Catch Next Moving API",
        "environment": "local",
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
        "database": "not_configured",
    }


def test_readiness_returns_503_when_database_is_unreachable(monkeypatch) -> None:
    class FailingConnectionFactory:
        def __init__(self, settings) -> None:
            del settings

        def connect(self):
            raise RuntimeError("database unavailable")

    monkeypatch.setattr(config, "_file_env_values", lambda: {})
    monkeypatch.setenv("SEARCH_DATABASE_URL", "postgresql://localhost:5432/search")
    monkeypatch.setattr(health, "PostgresConnectionFactory", FailingConnectionFactory)
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.get("/api/v1/health/readiness")

    assert response.status_code == 503
    assert response.json() == {
        "status": "failed",
        "service": "Catch Next Moving API",
        "database": "unreachable",
    }
