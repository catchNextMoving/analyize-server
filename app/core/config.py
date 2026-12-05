import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from math import isfinite
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import dotenv_values

SEARCH_OPERATION_SLA_SECONDS = 60
MAX_SOURCE_CANDLES = 3000
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGE_PIXELS = 12_000_000
MAX_IMAGE_DIMENSION = 4096
_SEARCH_REPOSITORY_BACKENDS = frozenset({"auto", "memory", "postgres"})
_METADATA_EXTRACTOR_BACKENDS = frozenset({"heuristic", "local_ocr", "hybrid", "openai"})
_SEARCH_INTENT_RESOLVER_BACKENDS = frozenset({"heuristic", "openai"})
_APP_ENV_ALIASES = {
    "local": "local",
    "test": "test",
    "dev": "development",
    "development": "development",
    "stage": "staging",
    "staging": "staging",
    "prod": "production",
    "production": "production",
}
_DEPLOYMENT_APP_ENVS = frozenset({"staging", "production"})


@dataclass(frozen=True)
class Settings:
    app_name: str = "Catch Next Moving API"
    app_env: str = "local"
    api_prefix: str = "/api/v1"
    monitoring_enabled: bool = False
    monitoring_username: str = "prometheus"
    monitoring_password: str | None = field(default=None, repr=False)
    monitoring_json_logs: bool = False
    monitoring_log_file: str | None = None
    monitoring_environment: str | None = None
    monitoring_instance: str | None = None
    deployment_slot: str | None = None
    database_url: str | None = field(default=None, repr=False)
    database_username: str | None = field(default=None, repr=False)
    database_password: str | None = field(default=None, repr=False)
    database_connect_timeout_seconds: int = 5
    database_statement_timeout_seconds: int = 20
    database_pool_min_size: int = 1
    database_pool_max_size: int = 4
    database_pool_acquire_timeout_seconds: float = 5.0
    database_max_source_candles: int = MAX_SOURCE_CANDLES
    search_max_image_bytes: int = MAX_IMAGE_BYTES
    search_max_image_pixels: int = MAX_IMAGE_PIXELS
    search_max_image_dimension: int = MAX_IMAGE_DIMENSION
    search_idempotency_redis_host: str | None = None
    search_idempotency_redis_port: int = 6380
    search_idempotency_redis_password: str | None = field(default=None, repr=False)
    search_idempotency_redis_database: int = 0
    search_idempotency_redis_connect_timeout_seconds: float = 2.0
    search_idempotency_redis_command_timeout_seconds: float = 2.0
    search_idempotency_redis_ssl_enabled: bool = False
    search_idempotency_redis_key_prefix: str = "weasel:chart-search:idempotency"
    search_idempotency_in_progress_ttl_seconds: int = SEARCH_OPERATION_SLA_SECONDS
    search_idempotency_completed_ttl_seconds: int = 3600
    search_idempotency_retry_after_seconds: int = 5
    search_retrieval_mode: str = "ann"
    search_window_index_root: str = "artifacts/window-index"
    search_hnsw_ef_search: int = 200
    search_hnsw_max_scan_tuples: int = 20000
    search_repository_backend: str = "auto"
    search_max_concurrency: int = 4
    ocr_engine_pool_size: int = 1
    opencv_num_threads: int | None = None
    ocr_onnx_intra_op_threads: int | None = None
    ocr_onnx_inter_op_threads: int | None = None
    metadata_extractor_backend: str = "local_ocr"
    search_intent_resolver_backend: str = "heuristic"
    openai_api_key: str | None = field(default=None, repr=False)
    openai_metadata_model: str = "gpt-5.5"
    openai_intent_model: str = "gpt-5.5"
    openai_request_timeout_seconds: int = 20
    openai_metadata_timezone: str = "Asia/Seoul"
    db_min_coverage_ratio: float = 0.7
    db_start_tolerance_intervals: int = 2

    def __post_init__(self) -> None:
        _require_int_at_least("SEARCH_MAX_CONCURRENCY", self.search_max_concurrency, 1)
        self._normalize_and_validate_labels()
        self._validate_service()
        self._validate_database()
        self._validate_image_limits()
        self._validate_idempotency()
        self._validate_execution()

    def _normalize_and_validate_labels(self) -> None:
        object.__setattr__(self, "app_name", self.app_name.strip())
        object.__setattr__(self, "app_env", _normalize_app_env(self.app_env))
        object.__setattr__(self, "api_prefix", self.api_prefix.strip())
        if self.monitoring_enabled and (
            not self.monitoring_username.strip()
            or not self.monitoring_password
            or not self.monitoring_password.strip()
        ):
            raise ValueError(
                "MONITORING_USERNAME and MONITORING_PASSWORD are required when monitoring is enabled"
            )
        if self.monitoring_log_file and not self.monitoring_json_logs:
            raise ValueError("MONITORING_LOG_FILE requires MONITORING_JSON_LOGS=true")
        for attribute, variable in (
            ("monitoring_environment", "MONITORING_ENVIRONMENT"),
            ("monitoring_instance", "MONITORING_INSTANCE"),
            ("deployment_slot", "DEPLOYMENT_SLOT"),
        ):
            value = _optional_text(getattr(self, attribute))
            if value is not None and not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", value):
                raise ValueError(
                    f"{variable} must be a deployment identifier of 1-128 letters, digits, underscores, dots, colons or hyphens"
                )
            object.__setattr__(self, attribute, value)
        object.__setattr__(self, "database_url", _optional_text(self.database_url))
        object.__setattr__(
            self, "database_username", _optional_text(self.database_username)
        )
        object.__setattr__(
            self, "database_password", _optional_text(self.database_password)
        )
        object.__setattr__(
            self,
            "search_idempotency_redis_host",
            _optional_text(self.search_idempotency_redis_host),
        )
        object.__setattr__(
            self,
            "search_idempotency_redis_password",
            _optional_text(self.search_idempotency_redis_password),
        )
        object.__setattr__(self, "openai_api_key", _optional_text(self.openai_api_key))
        object.__setattr__(
            self, "openai_metadata_model", self.openai_metadata_model.strip()
        )
        object.__setattr__(
            self, "openai_intent_model", self.openai_intent_model.strip()
        )
        object.__setattr__(
            self,
            "search_idempotency_redis_key_prefix",
            self.search_idempotency_redis_key_prefix.strip(),
        )
        object.__setattr__(
            self,
            "search_repository_backend",
            self.search_repository_backend.strip().lower(),
        )
        object.__setattr__(
            self,
            "metadata_extractor_backend",
            self.metadata_extractor_backend.strip().lower(),
        )
        object.__setattr__(
            self,
            "search_intent_resolver_backend",
            self.search_intent_resolver_backend.strip().lower(),
        )
        object.__setattr__(
            self,
            "openai_metadata_timezone",
            self.openai_metadata_timezone.strip(),
        )

    def _validate_service(self) -> None:
        if not self.app_name:
            raise ValueError("APP_NAME must not be empty")
        if (
            not self.api_prefix.startswith("/")
            or self.api_prefix == "/"
            or self.api_prefix.endswith("/")
            or "//" in self.api_prefix
        ):
            raise ValueError("API_PREFIX must start with '/' and must not end with '/'")
        _validate_choice(
            "SEARCH_REPOSITORY_BACKEND",
            self.search_repository_backend,
            _SEARCH_REPOSITORY_BACKENDS,
        )
        _validate_choice(
            "METADATA_EXTRACTOR_BACKEND",
            self.metadata_extractor_backend,
            _METADATA_EXTRACTOR_BACKENDS,
        )
        _validate_choice(
            "SEARCH_INTENT_RESOLVER_BACKEND",
            self.search_intent_resolver_backend,
            _SEARCH_INTENT_RESOLVER_BACKENDS,
        )

        _validate_choice(
            "SEARCH_RETRIEVAL_MODE", self.search_retrieval_mode, {"ann", "exact"}
        )
        if not 40 <= self.search_hnsw_ef_search <= 1000:
            raise ValueError("SEARCH_HNSW_EF_SEARCH must be between 40 and 1000")
        if not 1000 <= self.search_hnsw_max_scan_tuples <= 1000000:
            raise ValueError(
                "SEARCH_HNSW_MAX_SCAN_TUPLES must be between 1000 and 1000000"
            )

        if self.search_repository_backend == "postgres" and not self.database_url:
            raise ValueError(
                "SEARCH_DATABASE_URL or DATABASE_URL is required for the postgres backend"
            )
        if (
            self.app_env in _DEPLOYMENT_APP_ENVS
            and self.search_repository_backend == "auto"
            and not self.database_url
        ):
            raise ValueError(
                "SEARCH_DATABASE_URL or DATABASE_URL is required when "
                "SEARCH_REPOSITORY_BACKEND=auto in production"
            )
        if (
            self.search_idempotency_redis_host
            and not self.search_idempotency_redis_key_prefix
        ):
            raise ValueError(
                "SEARCH_IDEMPOTENCY_REDIS_KEY_PREFIX must not be empty when Redis is configured"
            )
        if self.metadata_extractor_backend == "openai" and not self.openai_api_key:
            raise ValueError(
                "OPENAI_API_KEY is required when METADATA_EXTRACTOR_BACKEND=openai"
            )
        if self.search_intent_resolver_backend == "openai" and not self.openai_api_key:
            raise ValueError(
                "OPENAI_API_KEY is required when SEARCH_INTENT_RESOLVER_BACKEND=openai"
            )
        if (
            self.metadata_extractor_backend == "openai"
            or (self.metadata_extractor_backend == "hybrid" and self.openai_api_key)
        ) and not self.openai_metadata_model.strip():
            raise ValueError(
                "OPENAI_METADATA_MODEL must not be empty for the active metadata backend"
            )
        if (
            self.search_intent_resolver_backend == "openai"
            and not self.openai_intent_model.strip()
        ):
            raise ValueError(
                "OPENAI_INTENT_MODEL must not be empty for the active intent backend"
            )

        try:
            ZoneInfo(self.openai_metadata_timezone)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(
                "OPENAI_METADATA_TIMEZONE must be a valid IANA timezone: "
                f"{self.openai_metadata_timezone}"
            ) from exc

    def _validate_database(self) -> None:
        _require_int_between(
            "DATABASE_CONNECT_TIMEOUT_SECONDS",
            self.database_connect_timeout_seconds,
            1,
            SEARCH_OPERATION_SLA_SECONDS - 1,
        )
        _require_int_between(
            "DATABASE_STATEMENT_TIMEOUT_SECONDS",
            self.database_statement_timeout_seconds,
            1,
            SEARCH_OPERATION_SLA_SECONDS - 1,
        )
        _require_int_between(
            "DATABASE_POOL_MIN_SIZE",
            self.database_pool_min_size,
            1,
            64,
        )
        _require_int_between(
            "DATABASE_POOL_MAX_SIZE",
            self.database_pool_max_size,
            1,
            64,
        )
        if self.database_pool_max_size < self.database_pool_min_size:
            raise ValueError(
                "DATABASE_POOL_MAX_SIZE must be greater than or equal to "
                "DATABASE_POOL_MIN_SIZE"
            )
        _require_finite_range(
            "DATABASE_POOL_ACQUIRE_TIMEOUT",
            self.database_pool_acquire_timeout_seconds,
            0.001,
            SEARCH_OPERATION_SLA_SECONDS - 1,
        )
        _require_int_between(
            "DATABASE_MAX_SOURCE_CANDLES",
            self.database_max_source_candles,
            144,
            MAX_SOURCE_CANDLES,
        )

    def _validate_image_limits(self) -> None:
        _require_int_between(
            "SEARCH_MAX_IMAGE_BYTES",
            self.search_max_image_bytes,
            1,
            MAX_IMAGE_BYTES,
        )
        _require_int_between(
            "SEARCH_MAX_IMAGE_PIXELS",
            self.search_max_image_pixels,
            1,
            MAX_IMAGE_PIXELS,
        )
        _require_int_between(
            "SEARCH_MAX_IMAGE_DIMENSION",
            self.search_max_image_dimension,
            1,
            MAX_IMAGE_DIMENSION,
        )

    def _validate_idempotency(self) -> None:
        _require_int_between(
            "SEARCH_IDEMPOTENCY_REDIS_PORT",
            self.search_idempotency_redis_port,
            1,
            65535,
        )
        _require_int_at_least(
            "SEARCH_IDEMPOTENCY_REDIS_DATABASE",
            self.search_idempotency_redis_database,
            0,
        )
        _require_finite_range(
            "SEARCH_IDEMPOTENCY_REDIS_CONNECT_TIMEOUT",
            self.search_idempotency_redis_connect_timeout_seconds,
            0.001,
            SEARCH_OPERATION_SLA_SECONDS - 1,
        )
        _require_finite_range(
            "SEARCH_IDEMPOTENCY_REDIS_COMMAND_TIMEOUT",
            self.search_idempotency_redis_command_timeout_seconds,
            0.001,
            SEARCH_OPERATION_SLA_SECONDS - 1,
        )
        _require_int_at_least(
            "SEARCH_IDEMPOTENCY_IN_PROGRESS_TTL_SECONDS",
            self.search_idempotency_in_progress_ttl_seconds,
            SEARCH_OPERATION_SLA_SECONDS,
        )
        _require_int_at_least(
            "SEARCH_IDEMPOTENCY_COMPLETED_TTL_SECONDS",
            self.search_idempotency_completed_ttl_seconds,
            1,
        )
        _require_int_at_least(
            "SEARCH_IDEMPOTENCY_RETRY_AFTER_SECONDS",
            self.search_idempotency_retry_after_seconds,
            1,
        )
        if (
            self.search_idempotency_retry_after_seconds
            >= self.search_idempotency_in_progress_ttl_seconds
        ):
            raise ValueError(
                "SEARCH_IDEMPOTENCY_RETRY_AFTER_SECONDS must be less than "
                "SEARCH_IDEMPOTENCY_IN_PROGRESS_TTL_SECONDS"
            )

    def _validate_execution(self) -> None:
        _require_int_at_least("OCR_ENGINE_POOL_SIZE", self.ocr_engine_pool_size, 1)
        if self.ocr_engine_pool_size > self.search_max_concurrency:
            raise ValueError(
                f"OCR_ENGINE_POOL_SIZE must be less than or equal to {self.search_max_concurrency}"
            )
        logical_cpu_count = os.cpu_count() or 1
        for attribute, variable in (
            ("opencv_num_threads", "OPENCV_NUM_THREADS"),
            ("ocr_onnx_intra_op_threads", "OCR_ONNX_INTRA_OP_THREADS"),
            ("ocr_onnx_inter_op_threads", "OCR_ONNX_INTER_OP_THREADS"),
        ):
            value = getattr(self, attribute)
            if value is not None:
                _require_int_at_least(variable, value, 1)
                if value > logical_cpu_count:
                    raise ValueError(
                        f"{variable} must be less than or equal to {logical_cpu_count}"
                    )
        _require_int_between(
            "OPENAI_REQUEST_TIMEOUT_SECONDS",
            self.openai_request_timeout_seconds,
            1,
            SEARCH_OPERATION_SLA_SECONDS - 1,
        )
        _require_finite_range(
            "DB_MIN_COVERAGE_RATIO",
            self.db_min_coverage_ratio,
            0.0,
            1.0,
        )
        _require_int_at_least(
            "DB_START_TOLERANCE_INTERVALS",
            self.db_start_tolerance_intervals,
            0,
        )


def _optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip()
    return normalized or None


def _normalize_app_env(value: str | None) -> str:
    normalized = (value or "").strip().lower()
    canonical = _APP_ENV_ALIASES.get(normalized)
    if canonical is None:
        choices = ", ".join(sorted(_APP_ENV_ALIASES))
        raise ValueError(f"APP_ENV must be one of: {choices}")
    return canonical


def _is_deployment_env(value: str | None) -> bool:
    return _normalize_app_env(value) in _DEPLOYMENT_APP_ENVS


def _validate_choice(name: str, value: str, allowed: frozenset[str]) -> None:
    if value not in allowed:
        choices = ", ".join(sorted(allowed))
        raise ValueError(f"{name} must be one of: {choices}")


def _require_int_at_least(name: str, value: int, minimum: int) -> None:
    if value < minimum:
        raise ValueError(f"{name} must be greater than or equal to {minimum}")


def _require_int_between(name: str, value: int, minimum: int, maximum: int) -> None:
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")


def _require_finite_range(
    name: str, value: float, minimum: float, maximum: float
) -> None:
    if not isfinite(value):
        raise ValueError(f"{name} must be finite")
    if value < minimum:
        raise ValueError(f"{name} must be greater than or equal to {minimum}")
    if value > maximum:
        raise ValueError(f"{name} must be less than or equal to {maximum}")


def _int_env(name: str, default: str) -> int:
    try: return int(_env(name, default))  # fmt: skip # noqa: E701
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be an integer") from exc


def _optional_int_env(name: str) -> int | None:
    raw_value = _optional_env(name)
    if raw_value is None: return None  # fmt: skip # noqa: E701
    try: return int(raw_value)  # fmt: skip # noqa: E701
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc


def _float_env(name: str, default: str) -> float:
    try: return float(_env(name, default))  # fmt: skip # noqa: E701
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a number") from exc


def _bool_env(name: str, default: str = "false") -> bool:
    raw_value = _env(name, default)
    normalized = raw_value.strip().lower() if raw_value is not None else ""
    if normalized in {"true", "1", "yes", "on"}:
        return True
    if normalized in {"false", "0", "no", "off"}:
        return False
    raise ValueError(f"{name} must be a boolean")


def _duration_seconds_env(name: str, default: str) -> float:
    raw_value = _env(name, default)
    normalized = raw_value.strip().lower() if raw_value is not None else ""
    match = re.fullmatch(r"(\d+(?:\.\d+)?)(ms|s|m)?", normalized)
    if not match:
        raise ValueError(f"{name} must be a duration such as 500ms, 2s, or 1m")
    value = float(match.group(1))
    unit = match.group(2) or "s"
    seconds = value * {"ms": 0.001, "s": 1.0, "m": 60.0}[unit]
    return seconds


@lru_cache
def get_settings() -> Settings:
    app_env = _normalize_app_env(_env("APP_ENV", Settings.app_env))
    metadata_model = _env("OPENAI_METADATA_MODEL", Settings.openai_metadata_model)
    search_max_concurrency = _int_env(
        "SEARCH_MAX_CONCURRENCY", str(Settings.search_max_concurrency)
    )
    return Settings(
        app_name=_env("APP_NAME", Settings.app_name),
        app_env=app_env,
        api_prefix=_env("API_PREFIX", Settings.api_prefix),
        monitoring_enabled=_bool_env(
            "MONITORING_ENABLED", str(Settings.monitoring_enabled)
        ),
        monitoring_username=_env("MONITORING_USERNAME", Settings.monitoring_username),
        monitoring_password=_optional_env("MONITORING_PASSWORD"),
        monitoring_json_logs=_bool_env(
            "MONITORING_JSON_LOGS", str(Settings.monitoring_json_logs)
        ),
        monitoring_log_file=_optional_env("MONITORING_LOG_FILE"),
        monitoring_environment=_optional_env("MONITORING_ENVIRONMENT"),
        monitoring_instance=_optional_env("MONITORING_INSTANCE")
        or _optional_env("HOSTNAME"),
        deployment_slot=_optional_env("DEPLOYMENT_SLOT"),
        database_url=_database_url(app_env),
        database_username=_database_username(app_env),
        database_password=_database_password(app_env),
        database_connect_timeout_seconds=_int_env(
            "DATABASE_CONNECT_TIMEOUT_SECONDS",
            str(Settings.database_connect_timeout_seconds),
        ),
        database_statement_timeout_seconds=_int_env(
            "DATABASE_STATEMENT_TIMEOUT_SECONDS",
            str(Settings.database_statement_timeout_seconds),
        ),
        database_pool_min_size=_int_env(
            "DATABASE_POOL_MIN_SIZE", str(Settings.database_pool_min_size)
        ),
        database_pool_max_size=_int_env(
            "DATABASE_POOL_MAX_SIZE", str(search_max_concurrency)
        ),
        database_pool_acquire_timeout_seconds=_duration_seconds_env(
            "DATABASE_POOL_ACQUIRE_TIMEOUT",
            str(Settings.database_pool_acquire_timeout_seconds),
        ),
        database_max_source_candles=_int_env(
            "DATABASE_MAX_SOURCE_CANDLES", str(Settings.database_max_source_candles)
        ),
        search_max_image_bytes=_int_env(
            "SEARCH_MAX_IMAGE_BYTES", str(Settings.search_max_image_bytes)
        ),
        search_max_image_pixels=_int_env(
            "SEARCH_MAX_IMAGE_PIXELS", str(Settings.search_max_image_pixels)
        ),
        search_max_image_dimension=_int_env(
            "SEARCH_MAX_IMAGE_DIMENSION", str(Settings.search_max_image_dimension)
        ),
        search_idempotency_redis_host=_optional_env("SEARCH_IDEMPOTENCY_REDIS_HOST"),
        search_idempotency_redis_port=_int_env(
            "SEARCH_IDEMPOTENCY_REDIS_PORT", str(Settings.search_idempotency_redis_port)
        ),
        search_idempotency_redis_password=_optional_env(
            "SEARCH_IDEMPOTENCY_REDIS_PASSWORD"
        ),
        search_idempotency_redis_database=_int_env(
            "SEARCH_IDEMPOTENCY_REDIS_DATABASE",
            str(Settings.search_idempotency_redis_database),
        ),
        search_idempotency_redis_connect_timeout_seconds=_duration_seconds_env(
            "SEARCH_IDEMPOTENCY_REDIS_CONNECT_TIMEOUT",
            str(Settings.search_idempotency_redis_connect_timeout_seconds),
        ),
        search_idempotency_redis_command_timeout_seconds=_duration_seconds_env(
            "SEARCH_IDEMPOTENCY_REDIS_COMMAND_TIMEOUT",
            str(Settings.search_idempotency_redis_command_timeout_seconds),
        ),
        search_idempotency_redis_ssl_enabled=_bool_env(
            "SEARCH_IDEMPOTENCY_REDIS_SSL_ENABLED",
            str(Settings.search_idempotency_redis_ssl_enabled),
        ),
        search_idempotency_redis_key_prefix=_env(
            "SEARCH_IDEMPOTENCY_REDIS_KEY_PREFIX",
            Settings.search_idempotency_redis_key_prefix,
        ),
        search_idempotency_in_progress_ttl_seconds=_int_env(
            "SEARCH_IDEMPOTENCY_IN_PROGRESS_TTL_SECONDS",
            str(Settings.search_idempotency_in_progress_ttl_seconds),
        ),
        search_idempotency_completed_ttl_seconds=_int_env(
            "SEARCH_IDEMPOTENCY_COMPLETED_TTL_SECONDS",
            str(Settings.search_idempotency_completed_ttl_seconds),
        ),
        search_idempotency_retry_after_seconds=_int_env(
            "SEARCH_IDEMPOTENCY_RETRY_AFTER_SECONDS",
            str(Settings.search_idempotency_retry_after_seconds),
        ),
        search_retrieval_mode=_env(
            "SEARCH_RETRIEVAL_MODE", Settings.search_retrieval_mode
        ),
        search_window_index_root=_env(
            "SEARCH_WINDOW_INDEX_ROOT", Settings.search_window_index_root
        ),
        search_hnsw_ef_search=_int_env(
            "SEARCH_HNSW_EF_SEARCH", str(Settings.search_hnsw_ef_search)
        ),
        search_hnsw_max_scan_tuples=_int_env(
            "SEARCH_HNSW_MAX_SCAN_TUPLES", str(Settings.search_hnsw_max_scan_tuples)
        ),
        search_repository_backend=_env(
            "SEARCH_REPOSITORY_BACKEND", Settings.search_repository_backend
        ),
        search_max_concurrency=search_max_concurrency,
        ocr_engine_pool_size=_int_env(
            "OCR_ENGINE_POOL_SIZE", str(Settings.ocr_engine_pool_size)
        ),
        opencv_num_threads=_optional_int_env("OPENCV_NUM_THREADS"),
        ocr_onnx_intra_op_threads=_optional_int_env("OCR_ONNX_INTRA_OP_THREADS"),
        ocr_onnx_inter_op_threads=_optional_int_env("OCR_ONNX_INTER_OP_THREADS"),
        metadata_extractor_backend=_env(
            "METADATA_EXTRACTOR_BACKEND", Settings.metadata_extractor_backend
        ),
        search_intent_resolver_backend=_env(
            "SEARCH_INTENT_RESOLVER_BACKEND", Settings.search_intent_resolver_backend
        ),
        openai_api_key=_optional_env("OPENAI_API_KEY"),
        openai_metadata_model=metadata_model,
        openai_intent_model=_env("OPENAI_INTENT_MODEL", metadata_model),
        openai_request_timeout_seconds=_int_env(
            "OPENAI_REQUEST_TIMEOUT_SECONDS",
            str(Settings.openai_request_timeout_seconds),
        ),
        openai_metadata_timezone=_env(
            "OPENAI_METADATA_TIMEZONE", Settings.openai_metadata_timezone
        ),
        db_min_coverage_ratio=_float_env(
            "DB_MIN_COVERAGE_RATIO", str(Settings.db_min_coverage_ratio)
        ),
        db_start_tolerance_intervals=_int_env(
            "DB_START_TOLERANCE_INTERVALS", str(Settings.db_start_tolerance_intervals)
        ),
    )


_clear_cached_settings = get_settings.cache_clear


def clear_settings_cache() -> None:
    _clear_cached_settings()
    file_cache_clear = getattr(_file_env_values, "cache_clear", None)
    if file_cache_clear is not None:
        file_cache_clear()


get_settings.cache_clear = clear_settings_cache  # type: ignore[attr-defined]


def _database_url(app_env: str) -> str | None:
    names = (
        ("SEARCH_DATABASE_URL", "DATABASE_URL", "DB_PROD_URL")
        if _is_deployment_env(app_env)
        else ("SEARCH_DATABASE_URL", "DATABASE_URL", "DB_LOCAL_URL", "TEST_DB_URL")
    )
    value = _first_env(*names)
    return _normalize_database_url(value) if value else None


def _database_username(app_env: str) -> str | None:
    names = (
        (
            "SEARCH_DATABASE_USERNAME",
            "DATABASE_USERNAME",
            "DB_PROD_USERNAME",
            "TEST_DB_USERNAME",
        )
        if _is_deployment_env(app_env)
        else (
            "SEARCH_DATABASE_USERNAME",
            "DATABASE_USERNAME",
            "DB_LOCAL_USERNAME",
            "TEST_DB_USERNAME",
        )
    )
    return _first_env(*names)


def _database_password(app_env: str) -> str | None:
    names = (
        (
            "SEARCH_DATABASE_PASSWORD",
            "DATABASE_PASSWORD",
            "DB_PROD_PASSWORD",
            "TEST_DB_PASSWORD",
        )
        if _is_deployment_env(app_env)
        else (
            "SEARCH_DATABASE_PASSWORD",
            "DATABASE_PASSWORD",
            "DB_LOCAL_PASSWORD",
            "TEST_DB_PASSWORD",
        )
    )
    return _first_env(*names)


def _first_env(*names: str) -> str | None:
    for name in names:
        value = _env(name)
        if value is not None:
            return _optional_text(value)
    return None


def _optional_env(name: str) -> str | None:
    return _optional_text(_env(name))


def _normalize_database_url(value: str) -> str:
    normalized = value.strip()
    if normalized.startswith("jdbc:"):
        return normalized.removeprefix("jdbc:")
    return normalized


@lru_cache
def _file_env_values() -> dict[str, str]:
    root = Path(__file__).resolve().parents[2]
    base_values = _read_env_file(root / ".env")
    if "APP_ENV" in os.environ:
        app_env = os.environ["APP_ENV"]
    else:
        app_env = base_values.get("APP_ENV") or "local"
    profile_values = _read_env_file(root / f".env.{app_env}") if app_env else {}
    return {**base_values, **profile_values}


def _read_env_file(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    return {
        key: value for key, value in dotenv_values(path).items() if value is not None
    }


def _env(name: str, default: str | None = None) -> str | None:
    if name in os.environ:
        return os.environ[name]
    return _file_env_values().get(name, default)
