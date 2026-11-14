import pytest

import app.core.config as config
from app.core.config import (
    SEARCH_OPERATION_SLA_SECONDS,
    Settings,
    clear_settings_cache,
    get_settings,
)


@pytest.fixture(autouse=True)
def _reset_settings_cache() -> None:
    clear_settings_cache()
    yield
    clear_settings_cache()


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


def test_settings_uses_dedicated_search_idempotency_redis_environment(
    monkeypatch,
) -> None:
    monkeypatch.setenv("SEARCH_IDEMPOTENCY_REDIS_HOST", "redis.internal")
    monkeypatch.setenv("SEARCH_IDEMPOTENCY_REDIS_PORT", "6380")
    monkeypatch.setenv("SEARCH_IDEMPOTENCY_REDIS_PASSWORD", "redis-password")
    monkeypatch.setenv("SEARCH_IDEMPOTENCY_REDIS_DATABASE", "4")
    monkeypatch.setenv("SEARCH_IDEMPOTENCY_REDIS_CONNECT_TIMEOUT", "500ms")
    monkeypatch.setenv("SEARCH_IDEMPOTENCY_REDIS_COMMAND_TIMEOUT", "3s")
    monkeypatch.setenv("SEARCH_IDEMPOTENCY_REDIS_SSL_ENABLED", "true")
    monkeypatch.setenv(
        "SEARCH_IDEMPOTENCY_REDIS_KEY_PREFIX", "test:chart-search:idempotency"
    )
    get_settings.cache_clear()

    settings = get_settings()

    assert settings.search_idempotency_redis_host == "redis.internal"
    assert settings.search_idempotency_redis_port == 6380
    assert settings.search_idempotency_redis_password == "redis-password"
    assert settings.search_idempotency_redis_database == 4
    assert settings.search_idempotency_redis_connect_timeout_seconds == 0.5
    assert settings.search_idempotency_redis_command_timeout_seconds == 3.0
    assert settings.search_idempotency_redis_ssl_enabled is True
    assert (
        settings.search_idempotency_redis_key_prefix == "test:chart-search:idempotency"
    )


def test_settings_rejects_invalid_redis_duration(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_IDEMPOTENCY_REDIS_CONNECT_TIMEOUT", "eventually")
    get_settings.cache_clear()

    with pytest.raises(
        ValueError, match="SEARCH_IDEMPOTENCY_REDIS_CONNECT_TIMEOUT must be a duration"
    ):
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

    with pytest.raises(
        ValueError, match="SEARCH_MAX_CONCURRENCY must be greater than or equal to 1"
    ):
        get_settings()


def test_ocr_engine_pool_size_defaults_to_one() -> None:
    assert Settings().ocr_engine_pool_size == 1


def test_ocr_engine_pool_size_uses_environment(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_MAX_CONCURRENCY", "4")
    monkeypatch.setenv("OCR_ENGINE_POOL_SIZE", "2")

    settings = get_settings()

    assert settings.ocr_engine_pool_size == 2


def test_ocr_engine_pool_size_rejects_value_above_search_concurrency(
    monkeypatch,
) -> None:
    monkeypatch.setenv("SEARCH_MAX_CONCURRENCY", "2")
    monkeypatch.setenv("OCR_ENGINE_POOL_SIZE", "3")

    with pytest.raises(
        ValueError,
        match="OCR_ENGINE_POOL_SIZE must be less than or equal to 2",
    ):
        get_settings()


def test_native_thread_settings_preserve_library_defaults(monkeypatch) -> None:
    monkeypatch.delenv("OPENCV_NUM_THREADS", raising=False)
    monkeypatch.delenv("OCR_ONNX_INTRA_OP_THREADS", raising=False)
    monkeypatch.delenv("OCR_ONNX_INTER_OP_THREADS", raising=False)

    settings = get_settings()

    assert settings.opencv_num_threads is None
    assert settings.ocr_onnx_intra_op_threads is None
    assert settings.ocr_onnx_inter_op_threads is None


def test_native_thread_settings_use_environment(monkeypatch) -> None:
    monkeypatch.setattr(config.os, "cpu_count", lambda: 8)
    monkeypatch.setenv("OPENCV_NUM_THREADS", "2")
    monkeypatch.setenv("OCR_ONNX_INTRA_OP_THREADS", "3")
    monkeypatch.setenv("OCR_ONNX_INTER_OP_THREADS", "1")

    settings = get_settings()

    assert settings.opencv_num_threads == 2
    assert settings.ocr_onnx_intra_op_threads == 3
    assert settings.ocr_onnx_inter_op_threads == 1


@pytest.mark.parametrize(
    "name",
    [
        "OPENCV_NUM_THREADS",
        "OCR_ONNX_INTRA_OP_THREADS",
        "OCR_ONNX_INTER_OP_THREADS",
    ],
)
def test_native_thread_settings_reject_zero(monkeypatch, name) -> None:
    monkeypatch.setenv(name, "0")

    with pytest.raises(ValueError, match=f"{name} must be greater than or equal to 1"):
        get_settings()


def test_native_thread_settings_reject_values_above_logical_cpus(monkeypatch) -> None:
    monkeypatch.setattr(config.os, "cpu_count", lambda: 4)
    monkeypatch.setenv("OCR_ONNX_INTRA_OP_THREADS", "5")

    with pytest.raises(
        ValueError,
        match="OCR_ONNX_INTRA_OP_THREADS must be less than or equal to 4",
    ):
        get_settings()


def test_settings_rejects_invalid_integer_environment(monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_CONNECT_TIMEOUT_SECONDS", "not-a-number")
    get_settings.cache_clear()

    with pytest.raises(
        ValueError, match="DATABASE_CONNECT_TIMEOUT_SECONDS must be an integer"
    ):
        get_settings()


def test_settings_rejects_out_of_range_coverage_ratio(monkeypatch) -> None:
    monkeypatch.setenv("DB_MIN_COVERAGE_RATIO", "1.5")
    get_settings.cache_clear()

    with pytest.raises(
        ValueError, match="DB_MIN_COVERAGE_RATIO must be less than or equal to 1.0"
    ):
        get_settings()


def test_settings_repr_redacts_secret_values() -> None:
    settings = Settings(
        database_url="postgresql://user:database-url-secret@localhost/search",
        database_username="database-username-secret",
        database_password="database-password-secret",
        search_idempotency_redis_password="redis-password-secret",
        openai_api_key="openai-key-secret",
    )

    rendered = repr(settings)

    assert "database-url-secret" not in rendered
    assert "database-username-secret" not in rendered
    assert "database-password-secret" not in rendered
    assert "redis-password-secret" not in rendered
    assert "openai-key-secret" not in rendered


@pytest.mark.parametrize("value", ["nan", "inf", "-inf"])
def test_settings_rejects_non_finite_float_environment(monkeypatch, value: str) -> None:
    monkeypatch.setenv("DB_MIN_COVERAGE_RATIO", value)

    with pytest.raises(ValueError, match="DB_MIN_COVERAGE_RATIO must be finite"):
        get_settings()


@pytest.mark.parametrize(
    ("field_name", "field_value", "expected_name"),
    [
        ("search_repository_backend", "sqlite", "SEARCH_REPOSITORY_BACKEND"),
        ("metadata_extractor_backend", "remote", "METADATA_EXTRACTOR_BACKEND"),
        ("search_intent_resolver_backend", "remote", "SEARCH_INTENT_RESOLVER_BACKEND"),
    ],
)
def test_settings_rejects_unknown_backend_at_startup(
    field_name: str,
    field_value: str,
    expected_name: str,
) -> None:
    with pytest.raises(ValueError, match=expected_name):
        Settings(**{field_name: field_value})


def test_settings_requires_database_url_for_active_postgres_backend() -> None:
    with pytest.raises(ValueError, match="DATABASE_URL"):
        Settings(search_repository_backend="postgres")


def test_settings_requires_database_url_for_production_auto_backend() -> None:
    with pytest.raises(ValueError, match="DATABASE_URL"):
        Settings(app_env="production", search_repository_backend="auto")


@pytest.mark.parametrize(
    ("value", "canonical"),
    [
        ("local", "local"),
        ("test", "test"),
        ("dev", "development"),
        ("development", "development"),
        ("stage", "staging"),
        ("staging", "staging"),
        ("prod", "production"),
        ("production", "production"),
    ],
)
def test_settings_normalizes_supported_app_environments(
    value: str,
    canonical: str,
) -> None:
    database_url = (
        "postgresql://localhost/search"
        if canonical in {"staging", "production"}
        else None
    )

    settings = Settings(app_env=value, database_url=database_url)

    assert settings.app_env == canonical


def test_settings_rejects_unknown_app_environment() -> None:
    with pytest.raises(ValueError, match="APP_ENV must be one of"):
        Settings(app_env="prodution")


def test_staging_auto_backend_requires_database_url() -> None:
    with pytest.raises(ValueError, match="DATABASE_URL"):
        Settings(app_env="stage", search_repository_backend="auto")


@pytest.mark.parametrize(
    "backend_field",
    ["metadata_extractor_backend", "search_intent_resolver_backend"],
)
def test_settings_requires_api_key_for_active_openai_backend(
    backend_field: str,
) -> None:
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        Settings(**{backend_field: "openai"})


def test_settings_does_not_require_openai_key_for_inactive_provider() -> None:
    settings = Settings(
        metadata_extractor_backend="hybrid",
        search_intent_resolver_backend="heuristic",
        openai_api_key=None,
        openai_metadata_model="",
    )

    assert settings.openai_api_key is None


@pytest.mark.parametrize("api_prefix", ["api/v1", "/", "/api/v1/", "/api//v1"])
def test_settings_rejects_invalid_api_prefix(api_prefix: str) -> None:
    with pytest.raises(ValueError, match="API_PREFIX"):
        Settings(api_prefix=api_prefix)


def test_settings_rejects_invalid_timezone() -> None:
    with pytest.raises(ValueError, match="valid IANA timezone"):
        Settings(openai_metadata_timezone="Mars/Olympus_Mons")


def test_explicit_empty_environment_overrides_lower_priority_database_value(
    monkeypatch,
) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    monkeypatch.setenv("METADATA_EXTRACTOR_BACKEND", "local_ocr")
    monkeypatch.setenv("SEARCH_INTENT_RESOLVER_BACKEND", "heuristic")
    monkeypatch.setenv("SEARCH_DATABASE_URL", "")
    monkeypatch.setenv("DATABASE_URL", "postgresql://localhost/search")

    settings = get_settings()

    assert settings.database_url is None


def test_openai_timeout_must_leave_room_within_search_sla() -> None:
    with pytest.raises(
        ValueError, match="OPENAI_REQUEST_TIMEOUT_SECONDS must be between 1 and 59"
    ):
        Settings(openai_request_timeout_seconds=SEARCH_OPERATION_SLA_SECONDS)


def test_idempotency_claim_must_cover_search_sla() -> None:
    with pytest.raises(
        ValueError,
        match="SEARCH_IDEMPOTENCY_IN_PROGRESS_TTL_SECONDS must be greater than or equal to 60",
    ):
        Settings(
            search_idempotency_in_progress_ttl_seconds=SEARCH_OPERATION_SLA_SECONDS - 1
        )


def test_legacy_cache_clear_api_refreshes_file_environment(monkeypatch) -> None:
    file_values = {"APP_NAME": "first-name"}

    def fake_read_env_file(path) -> dict[str, str]:
        return dict(file_values) if path.name == ".env" else {}

    monkeypatch.delenv("APP_NAME", raising=False)
    monkeypatch.setattr(config, "_read_env_file", fake_read_env_file)
    clear_settings_cache()
    assert get_settings().app_name == "first-name"

    file_values["APP_NAME"] = "second-name"
    get_settings.cache_clear()

    assert get_settings().app_name == "second-name"


def test_database_io_limits_use_environment(monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_STATEMENT_TIMEOUT_SECONDS", "15")
    monkeypatch.setenv("DATABASE_MAX_SOURCE_CANDLES", "500")

    settings = get_settings()

    assert settings.database_statement_timeout_seconds == 15
    assert settings.database_max_source_candles == 500


def test_database_pool_defaults_follow_search_concurrency(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_MAX_CONCURRENCY", "7")

    settings = get_settings()

    assert settings.database_pool_min_size == 1
    assert settings.database_pool_max_size == 7
    assert settings.database_pool_acquire_timeout_seconds == 5.0


def test_database_pool_settings_use_environment(monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_POOL_MIN_SIZE", "2")
    monkeypatch.setenv("DATABASE_POOL_MAX_SIZE", "8")
    monkeypatch.setenv("DATABASE_POOL_ACQUIRE_TIMEOUT", "750ms")

    settings = get_settings()

    assert settings.database_pool_min_size == 2
    assert settings.database_pool_max_size == 8
    assert settings.database_pool_acquire_timeout_seconds == 0.75


def test_database_pool_settings_reject_invalid_bounds() -> None:
    with pytest.raises(ValueError, match="DATABASE_POOL_MAX_SIZE"):
        Settings(database_pool_min_size=3, database_pool_max_size=2)
    with pytest.raises(ValueError, match="DATABASE_POOL_ACQUIRE_TIMEOUT"):
        Settings(database_pool_acquire_timeout_seconds=60)


def test_database_io_limits_must_fit_search_contract() -> None:
    with pytest.raises(ValueError, match="DATABASE_STATEMENT_TIMEOUT_SECONDS"):
        Settings(database_statement_timeout_seconds=SEARCH_OPERATION_SLA_SECONDS)
    with pytest.raises(ValueError, match="DATABASE_MAX_SOURCE_CANDLES"):
        Settings(database_max_source_candles=143)
    with pytest.raises(ValueError, match="DATABASE_MAX_SOURCE_CANDLES"):
        Settings(database_max_source_candles=3001)
    with pytest.raises(ValueError, match="DATABASE_CONNECT_TIMEOUT_SECONDS"):
        Settings(database_connect_timeout_seconds=60)
    with pytest.raises(ValueError, match="SEARCH_IDEMPOTENCY_REDIS_COMMAND_TIMEOUT"):
        Settings(search_idempotency_redis_command_timeout_seconds=60)


def test_image_input_limits_match_shared_eight_megabyte_policy() -> None:
    settings = Settings()

    assert settings.search_max_image_bytes == 8 * 1024 * 1024
    assert settings.search_max_image_pixels == 12_000_000
    assert settings.search_max_image_dimension == 4096


def test_image_byte_limit_cannot_exceed_shared_policy() -> None:
    with pytest.raises(ValueError, match="SEARCH_MAX_IMAGE_BYTES"):
        Settings(search_max_image_bytes=(8 * 1024 * 1024) + 1)


def test_image_limits_use_environment(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_MAX_IMAGE_BYTES", "1048576")
    monkeypatch.setenv("SEARCH_MAX_IMAGE_PIXELS", "2000000")
    monkeypatch.setenv("SEARCH_MAX_IMAGE_DIMENSION", "2048")

    settings = get_settings()

    assert settings.search_max_image_bytes == 1_048_576
    assert settings.search_max_image_pixels == 2_000_000
    assert settings.search_max_image_dimension == 2048


@pytest.mark.parametrize("explicit_instance", [None, "search-engine-green", ""])
def test_monitoring_identity_reads_deployment_environment(
    monkeypatch, explicit_instance
):
    monkeypatch.setattr(config, "_file_env_values", lambda: {})
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("MONITORING_ENVIRONMENT", "prod-eu")
    monkeypatch.setenv("DEPLOYMENT_SLOT", "green")
    monkeypatch.setenv("HOSTNAME", "search-container")
    if explicit_instance is None:
        monkeypatch.delenv("MONITORING_INSTANCE", raising=False)
    else:
        monkeypatch.setenv("MONITORING_INSTANCE", explicit_instance)
    settings = get_settings()
    assert settings.monitoring_environment == "prod-eu"
    assert settings.monitoring_instance == (explicit_instance or "search-container")
    assert settings.deployment_slot == "green"
    assert settings.app_env == "local"


@pytest.mark.parametrize(
    "field", ["monitoring_environment", "monitoring_instance", "deployment_slot"]
)
@pytest.mark.parametrize("value", ["bad value", "bad\nvalue", "x" * 129])
def test_monitoring_identity_rejects_unbounded_or_multiline_values(field, value):
    with pytest.raises(ValueError, match="deployment identifier"):
        Settings(**{field: value})


def test_environment_loader_uses_settings_defaults_without_duplicate_values(
    monkeypatch,
) -> None:
    monkeypatch.setattr(config, "_env", lambda name, default=None: default)
    assert get_settings() == Settings()


@pytest.mark.parametrize("value", [39, 1001])
def test_environment_and_direct_settings_apply_same_hnsw_limits(
    monkeypatch, value
) -> None:
    monkeypatch.setenv("SEARCH_HNSW_EF_SEARCH", str(value))
    with pytest.raises(ValueError) as direct: Settings(search_hnsw_ef_search=value)  # fmt: skip # noqa: E701
    with pytest.raises(ValueError) as environment: get_settings()  # fmt: skip # noqa: E701
    assert str(environment.value) == str(direct.value)
