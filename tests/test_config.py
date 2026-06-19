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
