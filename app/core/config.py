import os
from dataclasses import dataclass, field
from functools import lru_cache


@dataclass(frozen=True)
class Settings:
    app_name: str = "Catch Next Moving API"
    app_env: str = "local"
    api_prefix: str = "/api/v1"
    cors_origins: list[str] = field(default_factory=lambda: ["http://localhost:3000"])


def _csv_env(name: str, default: list[str]) -> list[str]:
    value = os.getenv(name)
    if not value:
        return default
    return [item.strip() for item in value.split(",") if item.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings(
        app_name=os.getenv("APP_NAME", "Catch Next Moving API"),
        app_env=os.getenv("APP_ENV", "local"),
        api_prefix=os.getenv("API_PREFIX", "/api/v1"),
        cors_origins=_csv_env("CORS_ORIGINS", ["http://localhost:3000"]),
    )
