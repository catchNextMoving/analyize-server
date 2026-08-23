import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from dotenv import dotenv_values


@dataclass(frozen=True)
class Settings:
    app_name: str = "Catch Next Moving API"
    app_env: str = "local"
    api_prefix: str = "/api/v1"
    cors_origins: list[str] = field(default_factory=lambda: ["http://localhost:3000"])
    database_url: str | None = None
    database_username: str | None = None
    database_password: str | None = None
    database_connect_timeout_seconds: int = 5
    search_idempotency_redis_host: str | None = None
    search_idempotency_redis_port: int = 6380
    search_idempotency_redis_password: str | None = None
    search_idempotency_redis_database: int = 0
    search_idempotency_redis_connect_timeout_seconds: float = 2.0
    search_idempotency_redis_command_timeout_seconds: float = 2.0
    search_idempotency_redis_ssl_enabled: bool = False
    search_idempotency_redis_key_prefix: str = "weasel:chart-search:idempotency"
    search_idempotency_in_progress_ttl_seconds: int = 60
    search_idempotency_completed_ttl_seconds: int = 3600
    search_idempotency_retry_after_seconds: int = 5
    search_idempotency_required: bool = False
    progressive_response_v2_enabled: bool = False
    search_repository_backend: str = "auto"
    search_max_concurrency: int = 4
    metadata_extractor_backend: str = "local_ocr"
    search_intent_resolver_backend: str = "heuristic"
    openai_api_key: str | None = None
    openai_metadata_model: str = "gpt-5.5"
    openai_intent_model: str = "gpt-5.5"
    openai_request_timeout_seconds: int = 20
    openai_metadata_timezone: str = "Asia/Seoul"
    db_min_coverage_ratio: float = 0.7
    db_start_tolerance_intervals: int = 2


def _csv_env(name: str, default: list[str]) -> list[str]:
    value = _env(name)
    if not value:
        return default
    return [item.strip() for item in value.split(",") if item.strip()]


def _int_env(name: str, default: str, min_value: int | None = None) -> int:
    raw_value = _env(name, default)
    try:
        value = int(raw_value or default)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if min_value is not None and value < min_value:
        raise ValueError(f"{name} must be greater than or equal to {min_value}")
    return value


def _float_env(
    name: str,
    default: str,
    min_value: float | None = None,
    max_value: float | None = None,
) -> float:
    raw_value = _env(name, default)
    try:
        value = float(raw_value or default)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number") from exc
    if min_value is not None and value < min_value:
        raise ValueError(f"{name} must be greater than or equal to {min_value}")
    if max_value is not None and value > max_value:
        raise ValueError(f"{name} must be less than or equal to {max_value}")
    return value


def _bool_env(name: str, default: str = "false") -> bool:
    raw_value = (_env(name, default) or default).strip().lower()
    if raw_value in {"true", "1", "yes", "on"}:
        return True
    if raw_value in {"false", "0", "no", "off"}:
        return False
    raise ValueError(f"{name} must be a boolean")


def _duration_seconds_env(name: str, default: str, min_value: float = 0.0) -> float:
    raw_value = (_env(name, default) or default).strip().lower()
    match = re.fullmatch(r"(\d+(?:\.\d+)?)(ms|s|m)?", raw_value)
    if not match:
        raise ValueError(f"{name} must be a duration such as 500ms, 2s, or 1m")
    value = float(match.group(1))
    unit = match.group(2) or "s"
    seconds = value * {"ms": 0.001, "s": 1.0, "m": 60.0}[unit]
    if seconds < min_value:
        raise ValueError(f"{name} must be greater than or equal to {min_value} seconds")
    return seconds


@lru_cache
def get_settings() -> Settings:
    app_env = _env("APP_ENV", "local")
    return Settings(
        app_name=_env("APP_NAME", "Catch Next Moving API"),
        app_env=app_env,
        api_prefix=_env("API_PREFIX", "/api/v1"),
        cors_origins=_csv_env("CORS_ORIGINS", ["http://localhost:3000"]),
        database_url=_database_url(app_env),
        database_username=_database_username(app_env),
        database_password=_database_password(app_env),
        database_connect_timeout_seconds=_int_env("DATABASE_CONNECT_TIMEOUT_SECONDS", "5", min_value=1),
        search_idempotency_redis_host=_env("SEARCH_IDEMPOTENCY_REDIS_HOST"),
        search_idempotency_redis_port=_int_env("SEARCH_IDEMPOTENCY_REDIS_PORT", "6380", min_value=1),
        search_idempotency_redis_password=_env("SEARCH_IDEMPOTENCY_REDIS_PASSWORD"),
        search_idempotency_redis_database=_int_env("SEARCH_IDEMPOTENCY_REDIS_DATABASE", "0", min_value=0),
        search_idempotency_redis_connect_timeout_seconds=_duration_seconds_env(
            "SEARCH_IDEMPOTENCY_REDIS_CONNECT_TIMEOUT", "2s", min_value=0.001
        ),
        search_idempotency_redis_command_timeout_seconds=_duration_seconds_env(
            "SEARCH_IDEMPOTENCY_REDIS_COMMAND_TIMEOUT", "2s", min_value=0.001
        ),
        search_idempotency_redis_ssl_enabled=_bool_env("SEARCH_IDEMPOTENCY_REDIS_SSL_ENABLED", "false"),
        search_idempotency_redis_key_prefix=_env(
            "SEARCH_IDEMPOTENCY_REDIS_KEY_PREFIX",
            "weasel:chart-search:idempotency",
        ),
        search_idempotency_in_progress_ttl_seconds=_int_env(
            "SEARCH_IDEMPOTENCY_IN_PROGRESS_TTL_SECONDS", "60", min_value=1
        ),
        search_idempotency_completed_ttl_seconds=_int_env(
            "SEARCH_IDEMPOTENCY_COMPLETED_TTL_SECONDS", "3600", min_value=1
        ),
        search_idempotency_retry_after_seconds=_int_env(
            "SEARCH_IDEMPOTENCY_RETRY_AFTER_SECONDS", "5", min_value=1
        ),
        search_idempotency_required=_bool_env("SEARCH_IDEMPOTENCY_REQUIRED", "false"),
        progressive_response_v2_enabled=_bool_env("PROGRESSIVE_RESPONSE_V2_ENABLED", "false"),
        search_repository_backend=_env("SEARCH_REPOSITORY_BACKEND", "auto"),
        search_max_concurrency=_int_env("SEARCH_MAX_CONCURRENCY", "4", min_value=1),
        metadata_extractor_backend=_env("METADATA_EXTRACTOR_BACKEND", "local_ocr"),
        search_intent_resolver_backend=_env("SEARCH_INTENT_RESOLVER_BACKEND", "heuristic"),
        openai_api_key=_env("OPENAI_API_KEY"),
        openai_metadata_model=_env("OPENAI_METADATA_MODEL", "gpt-5.5"),
        openai_intent_model=_env("OPENAI_INTENT_MODEL", _env("OPENAI_METADATA_MODEL", "gpt-5.5") or "gpt-5.5"),
        openai_request_timeout_seconds=_int_env("OPENAI_REQUEST_TIMEOUT_SECONDS", "20", min_value=1),
        openai_metadata_timezone=_env("OPENAI_METADATA_TIMEZONE", "Asia/Seoul"),
        db_min_coverage_ratio=_float_env("DB_MIN_COVERAGE_RATIO", "0.7", min_value=0.0, max_value=1.0),
        db_start_tolerance_intervals=_int_env("DB_START_TOLERANCE_INTERVALS", "2", min_value=0),
    )


def _database_url(app_env: str) -> str | None:
    explicit = _env("SEARCH_DATABASE_URL") or _env("DATABASE_URL")
    if explicit:
        return _normalize_database_url(explicit)
    if app_env == "prod":
        value = _env("DB_PROD_URL")
    else:
        value = _env("DB_LOCAL_URL") or _env("TEST_DB_URL")
    return _normalize_database_url(value) if value else None


def _database_username(app_env: str) -> str | None:
    return (
        _env("SEARCH_DATABASE_USERNAME")
        or _env("DATABASE_USERNAME")
        or (_env("DB_PROD_USERNAME") if app_env == "prod" else _env("DB_LOCAL_USERNAME"))
        or _env("TEST_DB_USERNAME")
    )


def _database_password(app_env: str) -> str | None:
    return (
        _env("SEARCH_DATABASE_PASSWORD")
        or _env("DATABASE_PASSWORD")
        or (_env("DB_PROD_PASSWORD") if app_env == "prod" else _env("DB_LOCAL_PASSWORD"))
        or _env("TEST_DB_PASSWORD")
    )


def _normalize_database_url(value: str) -> str:
    if value.startswith("jdbc:"):
        return value.removeprefix("jdbc:")
    return value


@lru_cache
def _file_env_values() -> dict[str, str]:
    root = Path(__file__).resolve().parents[2]
    base_values = _read_env_file(root / ".env")
    app_env = os.getenv("APP_ENV") or base_values.get("APP_ENV") or "local"
    profile_values = _read_env_file(root / f".env.{app_env}")
    return {**base_values, **profile_values}


def _read_env_file(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    return {
        key: value
        for key, value in dotenv_values(path).items()
        if value is not None
    }


def _env(name: str, default: str | None = None) -> str | None:
    return os.getenv(name) or _file_env_values().get(name) or default
