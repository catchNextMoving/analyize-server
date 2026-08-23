import pytest

from app.core.config import get_settings


def test_settings_reuses_spring_local_database_environment(monkeypatch) -> None:
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("DB_LOCAL_URL", "jdbc:postgresql://localhost:5432/weasel")
    monkeypatch.setenv("DB_LOCAL_USERNAME", "local_user")
    monkeypatch.setenv("DB_LOCAL_PASSWORD", "local_password")
    get_settings.cache_clear()

    settings = get_settings()

    assert settings.database_url == "postgresql://localhost:5432/weasel"
    assert settings.database_username == "local_user"
    assert settings.database_password == "local_password"


def test_search_database_environment_takes_precedence(monkeypatch) -> None:
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("DB_LOCAL_URL", "jdbc:postgresql://localhost:5432/weasel")
    monkeypatch.setenv("SEARCH_DATABASE_URL", "postgresql://localhost:5433/search")
    monkeypatch.setenv("SEARCH_DATABASE_USERNAME", "search_user")
    monkeypatch.setenv("SEARCH_DATABASE_PASSWORD", "search_password")
    get_settings.cache_clear()

    settings = get_settings()

    assert settings.database_url == "postgresql://localhost:5433/search"
    assert settings.database_username == "search_user"
    assert settings.database_password == "search_password"


def test_settings_uses_dedicated_search_idempotency_redis_environment(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_IDEMPOTENCY_REDIS_HOST", "redis.internal")
    monkeypatch.setenv("SEARCH_IDEMPOTENCY_REDIS_PORT", "6380")
    monkeypatch.setenv("SEARCH_IDEMPOTENCY_REDIS_PASSWORD", "redis-password")
    monkeypatch.setenv("SEARCH_IDEMPOTENCY_REDIS_DATABASE", "4")
    monkeypatch.setenv("SEARCH_IDEMPOTENCY_REDIS_CONNECT_TIMEOUT", "500ms")
    monkeypatch.setenv("SEARCH_IDEMPOTENCY_REDIS_COMMAND_TIMEOUT", "3s")
    monkeypatch.setenv("SEARCH_IDEMPOTENCY_REDIS_SSL_ENABLED", "true")
    monkeypatch.setenv("SEARCH_IDEMPOTENCY_REDIS_KEY_PREFIX", "test:chart-search:idempotency")
    get_settings.cache_clear()

    settings = get_settings()

    assert settings.search_idempotency_redis_host == "redis.internal"
    assert settings.search_idempotency_redis_port == 6380
    assert settings.search_idempotency_redis_password == "redis-password"
    assert settings.search_idempotency_redis_database == 4
    assert settings.search_idempotency_redis_connect_timeout_seconds == 0.5
    assert settings.search_idempotency_redis_command_timeout_seconds == 3.0
    assert settings.search_idempotency_redis_ssl_enabled is True
    assert settings.search_idempotency_redis_key_prefix == "test:chart-search:idempotency"


def test_settings_rejects_invalid_redis_duration(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_IDEMPOTENCY_REDIS_CONNECT_TIMEOUT", "eventually")
    get_settings.cache_clear()

    with pytest.raises(ValueError, match="SEARCH_IDEMPOTENCY_REDIS_CONNECT_TIMEOUT must be a duration"):
        get_settings()


def test_search_max_concurrency_defaults_to_four() -> None:
    from app.core.config import Settings

    assert Settings().search_max_concurrency == 4


def test_search_max_concurrency_uses_environment(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_MAX_CONCURRENCY", "6")
    get_settings.cache_clear()

    settings = get_settings()

    assert settings.search_max_concurrency == 6


def test_search_max_concurrency_rejects_zero(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_MAX_CONCURRENCY", "0")
    get_settings.cache_clear()

    with pytest.raises(ValueError, match="SEARCH_MAX_CONCURRENCY must be greater than or equal to 1"):
        get_settings()


def test_settings_rejects_invalid_integer_environment(monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_CONNECT_TIMEOUT_SECONDS", "not-a-number")
    get_settings.cache_clear()

    with pytest.raises(ValueError, match="DATABASE_CONNECT_TIMEOUT_SECONDS must be an integer"):
        get_settings()


def test_settings_rejects_out_of_range_coverage_ratio(monkeypatch) -> None:
    monkeypatch.setenv("DB_MIN_COVERAGE_RATIO", "1.5")
    get_settings.cache_clear()

    with pytest.raises(ValueError, match="DB_MIN_COVERAGE_RATIO must be less than or equal to 1.0"):
        get_settings()
