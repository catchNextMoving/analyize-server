import asyncio
import json
import multiprocessing
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import Event

import pytest
from fastapi.testclient import TestClient
from idempotency_support import install_passthrough_idempotency
from image_support import CANDLE_PNG
from redis_idempotency_support import FakeRedisClient
from redis_idempotency_support import make_idempotency_store as _store

import app.main as main
from app.core.canonical import canonical_json_hash
from app.core.concurrency import SearchTaskRunner
from app.core.config import Settings, get_settings
from app.core.idempotency import (
    ClaimDecision,
    IdempotencyClaim,
    IdempotencyCoordinator,
    IdempotencyKeyReused,
    IdempotencyRequestInProgress,
)
from app.domain.enums import SearchStatus
from app.domain.models import CONTEXT_SCHEMA_VERSION, FEATURE_VERSION
from app.main import create_app
from app.repositories.idempotency import RedisIdempotencyStore
from app.repositories.redis import RedisClient
from app.schemas.analysis import (
    EffectiveSearchOptionRequest,
    InputPatternResponse,
    SearchResultsResponse,
)
from app.services.progressive_search import (
    ProgressiveResponseValidationError,
    validate_progressive_response_json,
)

_VALID_PNG = CANDLE_PNG


def test_progressive_response_json_rejects_invalid_cached_contract() -> None:
    with pytest.raises(ProgressiveResponseValidationError):
        validate_progressive_response_json(
            '{"status":"ok"}',
            SearchResultsResponse,
        )


def test_redis_key_includes_image_analysis_execution_version() -> None:
    redis_key = _store().redis_key(
        "chart-search:req-versioned:input-pattern",
        "input-pattern",
    )

    assert ":account-policy-v1:" in redis_key


def test_two_coordinators_share_completed_response_and_execute_once() -> None:
    client = FakeRedisClient()
    first = IdempotencyCoordinator(_store(client))
    second = IdempotencyCoordinator(_store(client))
    calls = 0

    def operation() -> str:
        nonlocal calls
        calls += 1
        return "result"

    arguments = {
        "idempotency_key": "chart-search:100:input-pattern",
        "stage": "input-pattern",
        "payload_hash": "same-payload",
        "operation": operation,
        "serialize": lambda value: json.dumps({"value": value}),
        "cacheable": lambda _value: True,
        "image_hash": "image-hash",
    }

    initial = first.execute(**arguments)
    repeated = second.execute(**arguments)

    assert calls == 1
    assert initial.response_json == repeated.response_json == '{"value": "result"}'
    assert repeated.reused is True


def test_concurrent_coordinators_return_in_progress_without_duplicate_execution() -> (
    None
):
    client = FakeRedisClient()
    first = IdempotencyCoordinator(_store(client))
    second = IdempotencyCoordinator(_store(client))
    started = Event()
    release = Event()
    calls = 0

    def operation() -> str:
        nonlocal calls
        calls += 1
        started.set()
        assert release.wait(timeout=2)
        return "done"

    kwargs = {
        "idempotency_key": "chart-search:101:input-pattern",
        "stage": "input-pattern",
        "payload_hash": "same-payload",
        "operation": operation,
        "serialize": str,
        "cacheable": lambda _value: True,
    }
    with ThreadPoolExecutor(max_workers=2) as executor:
        first_call = executor.submit(first.execute, **kwargs)
        assert started.wait(timeout=2)
        second_call = executor.submit(second.execute, **kwargs)
        try:
            second_call.result(timeout=2)
            raise AssertionError("duplicate execution should be rejected")
        except IdempotencyRequestInProgress:
            pass
        release.set()
        assert first_call.result(timeout=2).response_json == "done"

    assert calls == 1


def test_same_idempotency_key_with_different_payload_is_rejected() -> None:
    coordinator = IdempotencyCoordinator(_store())
    common = {
        "idempotency_key": "chart-search:102:results",
        "stage": "results",
        "operation": lambda: "done",
        "serialize": str,
        "cacheable": lambda _value: True,
    }
    coordinator.execute(payload_hash="first", **common)

    try:
        coordinator.execute(payload_hash="second", **common)
        raise AssertionError("reused key should be rejected")
    except IdempotencyKeyReused:
        pass


@dataclass
class CountingInputPatternService:
    calls: int = 0
    status: SearchStatus = SearchStatus.OK
    started: Event | None = None
    release: Event | None = None

    def extract_input_pattern(
        self, request, image_bytes=None, image_filename=None
    ) -> InputPatternResponse:
        self.calls += 1
        if self.started is not None:
            self.started.set()
        if self.release is not None:
            assert self.release.wait(timeout=2)
        return InputPatternResponse(status=self.status, request_id=request.request_id)


def _idempotent_client(
    monkeypatch, service: CountingInputPatternService, redis_client=None
) -> TestClient:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    monkeypatch.setenv("SEARCH_IDEMPOTENCY_REDIS_HOST", "redis.test")
    get_settings.cache_clear()
    monkeypatch.setattr(
        main,
        "create_analysis_service",
        lambda *_args, **_kwargs: service,
    )
    app = create_app()
    app.state.search_idempotency_store = _store(redis_client)
    return TestClient(app)


def _input_pattern_call(
    client: TestClient, request_id: str = "req-idempotent", prompt: str | None = None
):
    request = {
        "request_id": request_id,
        "prompt_text": prompt,
        "search_options": {"search_profile": "fixed_window", "top_k": 10},
    }
    return client.post(
        "/api/v1/searches/input-pattern",
        headers={"Idempotency-Key": f"chart-search:{request_id}:input-pattern"},
        data={"request": json.dumps(request)},
        files={
            "image": ("BTCUSDT_1h_2024-01-01_2024-01-03.png", _VALID_PNG, "image/png")
        },
    )


def test_endpoint_reuses_completed_response_without_duplicate_openai_path(
    monkeypatch,
) -> None:
    service = CountingInputPatternService()
    client = _idempotent_client(monkeypatch, service)

    first = _input_pattern_call(client)
    repeated = _input_pattern_call(client)

    assert first.status_code == repeated.status_code == 200
    assert first.content == repeated.content
    assert service.calls == 1


def test_cancelled_caller_finishes_claim_and_reuses_completed_response() -> None:
    redis_client = FakeRedisClient()
    coordinator = IdempotencyCoordinator(_store(redis_client))
    runner = SearchTaskRunner(max_concurrency=1)
    started = Event()
    release = Event()
    calls = 0

    def operation() -> str:
        nonlocal calls
        calls += 1
        started.set()
        assert release.wait(timeout=2)
        return "completed-after-disconnect"

    arguments = {
        "idempotency_key": "chart-search:disconnect:input-pattern",
        "stage": "input-pattern",
        "payload_hash": "same-payload",
        "operation": operation,
        "serialize": str,
        "cacheable": lambda _value: True,
    }

    async def cancel_caller() -> None:
        task = asyncio.create_task(runner.run(coordinator.execute, **arguments))
        while not started.is_set():
            await asyncio.sleep(0.001)
        task.cancel()
        release.set()
        try:
            await task
        except asyncio.CancelledError:
            pass

    asyncio.run(cancel_caller())

    repeated = coordinator.execute(**arguments)

    assert calls == 1
    assert repeated.reused is True
    assert repeated.response_json == "completed-after-disconnect"


def test_deterministic_invalid_response_is_cached_but_failed_response_is_retryable(
    monkeypatch,
) -> None:
    invalid_service = CountingInputPatternService(status=SearchStatus.INVALID_REQUEST)
    invalid_client = _idempotent_client(monkeypatch, invalid_service)
    assert (
        _input_pattern_call(invalid_client, request_id="req-invalid").status_code == 200
    )
    assert (
        _input_pattern_call(invalid_client, request_id="req-invalid").status_code == 200
    )
    assert invalid_service.calls == 1

    failed_service = CountingInputPatternService(status=SearchStatus.FAILED)
    failed_client = _idempotent_client(monkeypatch, failed_service)
    assert (
        _input_pattern_call(failed_client, request_id="req-failed").status_code == 200
    )
    assert (
        _input_pattern_call(failed_client, request_id="req-failed").status_code == 200
    )
    assert failed_service.calls == 2


def test_endpoint_returns_in_progress_and_retry_after(monkeypatch) -> None:
    service = CountingInputPatternService(started=Event(), release=Event())
    client = _idempotent_client(monkeypatch, service)

    with ThreadPoolExecutor(max_workers=1) as executor:
        first = executor.submit(_input_pattern_call, client)
        assert service.started is not None and service.started.wait(timeout=2)
        repeated = _input_pattern_call(client)
        assert repeated.status_code == 409
        assert repeated.headers["Retry-After"] == "5"
        assert repeated.json()["error"]["code"] == "REQUEST_IN_PROGRESS"
        assert service.release is not None
        service.release.set()
        assert first.result(timeout=2).status_code == 200

    assert _input_pattern_call(client).status_code == 200
    assert service.calls == 1


def test_endpoint_rejects_reused_key_with_different_payload(monkeypatch) -> None:
    service = CountingInputPatternService()
    client = _idempotent_client(monkeypatch, service)
    assert _input_pattern_call(client, prompt="first").status_code == 200

    response = _input_pattern_call(client, prompt="different")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"
    assert service.calls == 1


def test_redis_claim_failure_is_fail_closed_before_service_call(monkeypatch) -> None:
    redis_client = FakeRedisClient()
    redis_client.fail_claim = True
    service = CountingInputPatternService()
    client = _idempotent_client(monkeypatch, service, redis_client)

    response = _input_pattern_call(client)

    assert response.status_code == 503
    assert response.headers["Retry-After"] == "5"
    assert response.json()["error"]["code"] == "IDEMPOTENCY_STORE_UNAVAILABLE"
    assert service.calls == 0


def test_redis_completion_failure_does_not_return_success(monkeypatch) -> None:
    redis_client = FakeRedisClient()
    redis_client.fail_complete = True
    service = CountingInputPatternService()
    client = _idempotent_client(monkeypatch, service, redis_client)

    response = _input_pattern_call(client)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "IDEMPOTENCY_STORE_UNAVAILABLE"
    assert service.calls == 1


def test_idempotency_key_is_always_required_and_validated(monkeypatch) -> None:
    service = CountingInputPatternService()
    client = _idempotent_client(monkeypatch, service)
    request = {
        "request_id": "req-key-contract",
        "search_options": {"search_profile": "fixed_window", "top_k": 10},
    }
    missing = client.post(
        "/api/v1/searches/input-pattern",
        data={"request": json.dumps(request)},
        files={"image": ("chart.png", _VALID_PNG, "image/png")},
    )
    invalid = client.post(
        "/api/v1/searches/input-pattern",
        headers={"Idempotency-Key": "chart-search:other:input-pattern"},
        data={"request": json.dumps(request)},
        files={"image": ("chart.png", _VALID_PNG, "image/png")},
    )

    assert missing.status_code == 400
    assert missing.json()["error"]["code"] == "IDEMPOTENCY_KEY_REQUIRED"
    assert invalid.status_code == 400
    assert invalid.json()["error"]["code"] == "INVALID_IDEMPOTENCY_KEY"
    assert service.calls == 0


def test_removed_legacy_response_flag_cannot_disable_v2_contract(
    monkeypatch,
) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    monkeypatch.setenv("PROGRESSIVE_RESPONSE_V2_ENABLED", "false")
    get_settings.cache_clear()
    app = create_app()
    install_passthrough_idempotency(app)
    client = TestClient(app)
    response = client.post(
        "/api/v1/searches/input-pattern",
        headers={
            "Idempotency-Key": "chart-search:req-always-v2-response:input-pattern"
        },
        data={
            "request": json.dumps(
                {
                    "request_id": "req-always-v2-response",
                    "search_options": {"search_profile": "fixed_window", "top_k": 10},
                }
            )
        },
        files={
            "image": ("BTCUSDT_1h_2024-01-01_2024-01-03.png", _VALID_PNG, "image/png")
        },
    )
    body = response.json()

    assert response.status_code == 200
    assert body["effective_search_options"] is not None
    assert body["effective_search_options_hash"]
    assert body["search_context"]["contextSchemaVersion"] == CONTEXT_SCHEMA_VERSION
    assert (
        body["search_context"]["effectiveSearchOptionsHash"]
        == body["effective_search_options_hash"]
    )


def test_input_returns_effective_options_hash_and_results_reject_changes(
    monkeypatch,
) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    app = create_app()
    install_passthrough_idempotency(app)
    client = TestClient(app)
    prepared = client.post(
        "/api/v1/searches/input-pattern",
        headers={"Idempotency-Key": "chart-search:req-effective-options:input-pattern"},
        data={
            "request": json.dumps(
                {
                    "request_id": "req-effective-options",
                    "prompt_text": "BTC 1시간봉에서 선물만 보고 ETH는 제외",
                    "date_range": {
                        "start_time": "2024-01-01T00:00:00+00:00",
                        "end_time": "2024-01-03T00:00:00+00:00",
                    },
                    "search_options": {"search_profile": "fixed_window", "top_k": 10},
                }
            )
        },
        files={
            "image": ("BTCUSDT_1h_2024-01-01_2024-01-03.png", _VALID_PNG, "image/png")
        },
    )
    assert prepared.status_code == 200
    body = prepared.json()
    assert (
        body["effective_search_options"]["window_size"]
        == body["search_context"]["windowSize"]
    )
    assert body["effective_search_options"]["filters"]["market_types"] == [
        "USD_M_FUTURES"
    ]
    assert body["search_context"]["contextSchemaVersion"] == CONTEXT_SCHEMA_VERSION
    assert body["search_context"]["featureVersion"] == FEATURE_VERSION
    assert (
        body["search_context"]["effectiveSearchOptionsHash"]
        == body["effective_search_options_hash"]
    )

    changed_options = dict(body["effective_search_options"])
    changed_options["top_k"] = 20
    mismatched = client.post(
        "/api/v1/searches/results",
        headers={"Idempotency-Key": "chart-search:req-effective-options:results"},
        json={
            "request_id": "req-effective-options",
            "input_pattern": body["input_pattern"],
            "search_context": body["search_context"],
            "search_options": changed_options,
        },
    )
    assert mismatched.status_code == 409
    assert mismatched.json()["error"]["code"] == "SEARCH_OPTIONS_MISMATCH"


def test_results_distinguishes_feature_and_context_version_mismatch(
    monkeypatch,
) -> None:
    get_settings.cache_clear()
    client = TestClient(create_app())
    base_context = {
        "request_id": "req-version",
        "querySource": "db_ohlcv",
        "searchProfile": "fixed_window",
        "windowSize": 48,
        "distanceMetric": "l2",
        "featureVersion": "stale-feature",
        "contextSchemaVersion": CONTEXT_SCHEMA_VERSION,
        "effectiveSearchOptionsHash": "hash",
        "featureVector": [0.0] * 192,
    }
    payload = {
        "request_id": "req-version",
        "input_pattern": {"assetClass": "crypto", "market": "BINANCE", "pointCount": 0},
        "search_context": base_context,
        "search_options": {
            "search_profile": "fixed_window",
            "window_size": 48,
            "top_k": 10,
        },
    }
    headers = {"Idempotency-Key": "chart-search:req-version:results"}
    feature = client.post("/api/v1/searches/results", headers=headers, json=payload)
    assert feature.status_code == 409
    assert feature.json()["error"]["code"] == "FEATURE_VERSION_MISMATCH"

    payload["search_context"]["featureVersion"] = FEATURE_VERSION
    payload["search_context"]["contextSchemaVersion"] = "stale-context"
    context = client.post("/api/v1/searches/results", headers=headers, json=payload)
    assert context.status_code == 409
    assert context.json()["error"]["code"] == "CONTEXT_SCHEMA_VERSION_MISMATCH"


@dataclass
class CountingResultsService:
    calls: int = 0

    def search_results(self, request) -> SearchResultsResponse:
        self.calls += 1
        return SearchResultsResponse(
            status=SearchStatus.OK, request_id=request.request_id
        )


def test_results_endpoint_reuses_completed_search_response(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    monkeypatch.setenv("SEARCH_IDEMPOTENCY_REDIS_HOST", "redis.test")
    get_settings.cache_clear()
    service = CountingResultsService()
    monkeypatch.setattr(
        main,
        "create_analysis_service",
        lambda *_args, **_kwargs: service,
    )
    app = create_app()
    app.state.search_idempotency_store = _store()
    client = TestClient(app)
    search_options = EffectiveSearchOptionRequest.model_validate(
        {
            "search_profile": "fixed_window",
            "window_size": 48,
            "top_k": 10,
        }
    )
    serialized_options = search_options.model_dump(mode="json", by_alias=True)
    payload = {
        "request_id": "req-results-idempotent",
        "input_pattern": {"assetClass": "crypto", "market": "BINANCE", "pointCount": 0},
        "search_context": {
            "request_id": "req-results-idempotent",
            "querySource": "db_ohlcv",
            "searchProfile": "fixed_window",
            "windowSize": 48,
            "distanceMetric": "l2",
            "featureVersion": FEATURE_VERSION,
            "contextSchemaVersion": CONTEXT_SCHEMA_VERSION,
            "effectiveSearchOptionsHash": canonical_json_hash(serialized_options),
            "featureVector": [0.0] * 192,
        },
        "search_options": serialized_options,
    }
    app.state.search_idempotency_store.check_account_tier(
        "req-results-idempotent", "FREE", initialize=True
    )
    headers = {"Idempotency-Key": "chart-search:req-results-idempotent:results"}

    first = client.post("/api/v1/searches/results", headers=headers, json=payload)
    repeated = client.post("/api/v1/searches/results", headers=headers, json=payload)

    assert first.status_code == repeated.status_code == 200
    assert first.content == repeated.content
    assert service.calls == 1


def test_results_never_exceed_effective_result_limit(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    app = create_app()
    install_passthrough_idempotency(app)
    client = TestClient(app)

    for result_limit in (10, 20, 30):
        request_id = f"req-result-limit-{result_limit}"
        prepared = client.post(
            "/api/v1/searches/input-pattern",
            headers={"Idempotency-Key": f"chart-search:{request_id}:input-pattern"},
            data={
                "request": json.dumps(
                    {
                        "request_id": request_id,
                        "search_options": {
                            "search_profile": "fixed_window",
                            "top_k": result_limit,
                        },
                    }
                )
            },
            files={
                "image": (
                    "BTCUSDT_1h_2024-01-01_2024-01-03.png",
                    _VALID_PNG,
                    "image/png",
                )
            },
        ).json()
        response = client.post(
            "/api/v1/searches/results",
            headers={"Idempotency-Key": f"chart-search:{request_id}:results"},
            json={
                "request_id": request_id,
                "input_pattern": prepared["input_pattern"],
                "search_context": prepared["search_context"],
                "search_options": prepared["effective_search_options"],
            },
        )
        assert response.status_code == 200
        assert response.json()["result_set"]["resultCount"] <= result_limit


def _real_redis_claim_worker(
    settings_payload: dict, idempotency_key: str, result_queue
) -> None:
    settings = Settings(**settings_payload)
    redis_client = RedisClient(settings)
    store = RedisIdempotencyStore(
        redis_client,
        key_prefix=settings.search_idempotency_redis_key_prefix,
        in_progress_ttl_seconds=60,
        completed_ttl_seconds=3600,
    )
    try:
        claim = store.claim(
            idempotency_key=idempotency_key,
            stage="input-pattern",
            payload_hash="same-payload",
            image_hash="same-image",
        )
        result_queue.put(claim.decision.value)
    finally:
        redis_client.close()


@pytest.mark.integration
def test_real_redis_atomic_claim_is_safe_across_processes() -> None:
    host = os.getenv("SEARCH_IDEMPOTENCY_REDIS_TEST_HOST")
    if not host:
        pytest.skip(
            "set SEARCH_IDEMPOTENCY_REDIS_TEST_HOST to run the real Redis multi-process test"
        )
    settings = Settings(
        search_idempotency_redis_host=host,
        search_idempotency_redis_port=int(
            os.getenv("SEARCH_IDEMPOTENCY_REDIS_TEST_PORT", "6380")
        ),
        search_idempotency_redis_password=os.getenv(
            "SEARCH_IDEMPOTENCY_REDIS_TEST_PASSWORD"
        ),
        search_idempotency_redis_database=int(
            os.getenv("SEARCH_IDEMPOTENCY_REDIS_TEST_DATABASE", "0")
        ),
        search_idempotency_redis_key_prefix=f"test:chart-search:process:{os.getpid()}",
    )
    settings_payload = {
        "search_idempotency_redis_host": settings.search_idempotency_redis_host,
        "search_idempotency_redis_port": settings.search_idempotency_redis_port,
        "search_idempotency_redis_password": settings.search_idempotency_redis_password,
        "search_idempotency_redis_database": settings.search_idempotency_redis_database,
        "search_idempotency_redis_key_prefix": settings.search_idempotency_redis_key_prefix,
    }
    idempotency_key = "chart-search:multiprocess:input-pattern"
    context = multiprocessing.get_context("spawn")
    queue = context.Queue()
    processes = [
        context.Process(
            target=_real_redis_claim_worker,
            args=(settings_payload, idempotency_key, queue),
        )
        for _ in range(2)
    ]
    for process in processes:
        process.start()
    for process in processes:
        process.join(timeout=10)
        assert process.exitcode == 0

    assert sorted(queue.get(timeout=2) for _ in processes) == [
        "ACQUIRED",
        "IN_PROGRESS",
    ]

    redis_client = RedisClient(settings)
    store = RedisIdempotencyStore(
        redis_client,
        key_prefix=settings.search_idempotency_redis_key_prefix,
        in_progress_ttl_seconds=60,
        completed_ttl_seconds=3600,
    )
    try:
        redis_key = store.redis_key(idempotency_key, "input-pattern")
        client = redis_client.raw_client
        assert client.info("server")["redis_version"].startswith("8.2.")
        in_progress_ttl = client.ttl(redis_key)
        record = json.loads(client.get(redis_key))
        assert 0 < in_progress_ttl <= 60

        store.complete(
            IdempotencyClaim(
                decision=ClaimDecision.ACQUIRED,
                redis_key=redis_key,
                execution_token=record["execution_token"],
            ),
            '{"status":"ok"}',
        )
        completed_ttl = client.ttl(redis_key)
        client.delete(redis_key)
        assert 3500 < completed_ttl <= 3600
    finally:
        redis_client.close()


def test_rejected_image_is_validated_once_and_reused_after_claim(monkeypatch):
    from unittest.mock import Mock

    import numpy as np
    from image_support import encode_image

    from app.features.chart_image_validation import LocalChartImageValidator
    from app.services.analysis_service import AnalysisService

    redis_client = FakeRedisClient()
    validator = LocalChartImageValidator()
    original_validate = validator.validate

    def validate_after_claim(image_bytes):
        assert redis_client.values
        return original_validate(image_bytes)

    validator.validate = Mock(side_effect=validate_after_claim)
    service = AnalysisService(image_validator=validator)
    client = _idempotent_client(monkeypatch, service, redis_client)
    content = encode_image(np.zeros((420, 760, 3), np.uint8))
    responses = [
        client.post(
            "/api/v1/searches/input-pattern",
            headers={"Idempotency-Key": "chart-search:rejected-image:input-pattern"},
            data={"request": json.dumps({"request_id": "rejected-image"})},
            files={"image": ("chart.png", content, "image/png")},
        )
        for _ in range(2)
    ]
    assert responses[0].status_code == responses[1].status_code == 200
    assert responses[0].content == responses[1].content
    assert responses[0].json()["warnings"][0]["code"] == "image_replacement_required"
    validator.validate.assert_called_once()


def test_previous_execution_cache_cannot_bypass_image_validation(monkeypatch):
    from unittest.mock import Mock

    import numpy as np
    from image_support import encode_image

    from app.core.canonical import canonical_payload_hash
    from app.features.chart_image_validation import LocalChartImageValidator
    from app.schemas.analysis import AnalysisSearchRequest
    from app.services.analysis_service import AnalysisService

    redis_client = FakeRedisClient()
    request = AnalysisSearchRequest(request_id="old-cache")
    content = encode_image(np.zeros((420, 760, 3), np.uint8))
    payload_hash, _ = canonical_payload_hash(
        request.model_dump(mode="json", by_alias=True), image_bytes=content
    )
    current_key = _store(redis_client).redis_key(
        "chart-search:old-cache:input-pattern", "input-pattern"
    )
    previous_key = current_key.replace(":account-policy-v1:", ":image-analysis-v2:")
    assert previous_key != current_key
    old_record = json.dumps(
        {
            "status": "COMPLETED",
            "payload_hash": payload_hash,
            "response_json": '{"status":"ok","request_id":"old-cache"}',
        }
    )
    redis_client.values[previous_key] = old_record
    validator = LocalChartImageValidator()
    validator.validate = Mock(wraps=validator.validate)
    client = _idempotent_client(
        monkeypatch, AnalysisService(image_validator=validator), redis_client
    )
    response = client.post(
        "/api/v1/searches/input-pattern",
        headers={"Idempotency-Key": "chart-search:old-cache:input-pattern"},
        data={"request": json.dumps({"request_id": "old-cache"})},
        files={"image": ("chart.png", content, "image/png")},
    )
    assert response.status_code == 200
    assert response.json()["warnings"][0]["code"] == "image_replacement_required"
    validator.validate.assert_called_once()
    assert redis_client.values[previous_key] == old_record
    assert json.loads(redis_client.values[current_key])["status"] == "COMPLETED"


def test_replacement_image_requires_new_request_and_can_then_proceed(monkeypatch):
    import numpy as np
    from image_support import encode_image

    from app.services.analysis_service import AnalysisService

    client = _idempotent_client(monkeypatch, AnalysisService())

    def send(request_id, content):
        return client.post(
            "/api/v1/searches/input-pattern",
            headers={"Idempotency-Key": f"chart-search:{request_id}:input-pattern"},
            data={
                "request": json.dumps(
                    {
                        "request_id": request_id,
                        "search_options": {"search_profile": "fixed_window"},
                    }
                )
            },
            files={
                "image": ("BTCUSDT_1h_2024-01-01_2024-01-03.png", content, "image/png")
            },
        )

    rejected = send("first-image", encode_image(np.zeros((420, 760, 3), np.uint8)))
    conflict = send("first-image", CANDLE_PNG)
    accepted = send("replacement-image", CANDLE_PNG)
    assert rejected.status_code == 200
    assert rejected.json()["status"] == "needs_clarification"
    assert rejected.json()["search_context"] is None
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"
    assert accepted.status_code == 200
    assert accepted.json()["status"] == "ok"
    assert accepted.json()["search_context"] is not None


@pytest.mark.integration
def test_real_redis_replacement_response_reuse_and_new_image(monkeypatch):
    from uuid import uuid4

    import numpy as np
    from image_support import encode_image

    from app.services.analysis_service import AnalysisService

    host = os.getenv("SEARCH_IDEMPOTENCY_REDIS_TEST_HOST")
    if not host:
        pytest.skip("requires isolated live Redis")
    redis_client = RedisClient(
        Settings(
            search_idempotency_redis_host=host,
            search_idempotency_redis_port=int(
                os.getenv("SEARCH_IDEMPOTENCY_REDIS_TEST_PORT", "6380")
            ),
            search_idempotency_redis_password=os.getenv(
                "SEARCH_IDEMPOTENCY_REDIS_TEST_PASSWORD"
            ),
            search_idempotency_redis_database=int(
                os.getenv("SEARCH_IDEMPOTENCY_REDIS_TEST_DATABASE", "0")
            ),
        )
    )
    request_ids = [f"image-test-{uuid4().hex}" for _ in range(2)]
    store = _store(redis_client)
    keys = [
        store.redis_key(f"chart-search:{request_id}:input-pattern", "input-pattern")
        for request_id in request_ids
    ]
    client = _idempotent_client(monkeypatch, AnalysisService(), redis_client)

    def send(request_id, content):
        return client.post(
            "/api/v1/searches/input-pattern",
            headers={"Idempotency-Key": f"chart-search:{request_id}:input-pattern"},
            data={
                "request": json.dumps(
                    {
                        "request_id": request_id,
                        "search_options": {"search_profile": "fixed_window"},
                    }
                )
            },
            files={
                "image": ("BTCUSDT_1h_2024-01-01_2024-01-03.png", content, "image/png")
            },
        )

    try:
        content = encode_image(np.zeros((420, 760, 3), np.uint8))
        first = send(request_ids[0], content)
        retry = send(request_ids[0], content)
        assert first.status_code == retry.status_code == 200
        assert first.content == retry.content
        assert first.json()["warnings"][0]["code"] == "image_replacement_required"
        record = json.loads(redis_client.raw_client.get(keys[0]))
        assert record["status"] == "COMPLETED"
        assert json.loads(record["response_json"])["search_context"] is None
        assert 0 < redis_client.raw_client.ttl(keys[0]) <= 3600
        conflict = send(request_ids[0], CANDLE_PNG)
        assert conflict.status_code == 409
        assert conflict.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"
        replacement = send(request_ids[1], CANDLE_PNG)
        assert replacement.status_code == 200
        assert replacement.json()["status"] == "ok"
        assert replacement.json()["search_context"] is not None
    finally:
        redis_client.raw_client.delete(
            *keys, *(store.account_tier_key(rid) for rid in request_ids)
        )
        redis_client.close()
        client.close()


def test_unsupported_intent_warning_is_cached_and_prompt_change_requires_new_key(
    monkeypatch,
):
    from unittest.mock import Mock

    from app.services.analysis_service import AnalysisService

    service = AnalysisService()
    resolver = service.request_resolver.search_intent_resolver
    resolver.resolve = Mock(wraps=resolver.resolve)
    client = _idempotent_client(monkeypatch, service)
    first = _input_pattern_call(
        client, prompt="RSI가 30 이하이고 마지막에 거래량이 터지는 조건"
    )
    retry = _input_pattern_call(
        client, prompt="RSI가 30 이하이고 마지막에 거래량이 터지는 조건"
    )
    changed = _input_pattern_call(client, prompt="RSI가 50 이하인 조건")
    new_request = _input_pattern_call(
        client, request_id="new-intent", prompt="RSI가 50 이하인 조건"
    )
    assert first.status_code == retry.status_code == new_request.status_code == 200
    assert first.content == retry.content
    assert first.json()["status"] == new_request.json()["status"] == "ok"
    assert (
        sum(
            warning["code"] == "account_tier_restricted"
            for warning in first.json()["warnings"]
        )
        == 1
    )
    assert changed.status_code == 409
    assert changed.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"
    assert resolver.resolve.call_count == 2


def test_previous_intent_cache_cannot_hide_unsupported_warning(monkeypatch):
    from app.core.canonical import canonical_payload_hash
    from app.schemas.analysis import AnalysisSearchRequest
    from app.services.analysis_service import AnalysisService

    redis_client = FakeRedisClient()
    request = AnalysisSearchRequest.model_validate(
        {
            "request_id": "old-intent-cache",
            "prompt_text": "RSI가 30 이하인 구간",
            "search_options": {"search_profile": "fixed_window", "top_k": 10},
        }
    )
    payload_hash, _ = canonical_payload_hash(
        request.model_dump(mode="json", by_alias=True), image_bytes=CANDLE_PNG
    )
    key = _store(redis_client).redis_key(
        "chart-search:old-intent-cache:input-pattern", "input-pattern"
    )
    previous_key = key.replace(":account-policy-v1:", ":image-analysis-v3:")
    assert previous_key != key
    old_record = json.dumps(
        {
            "status": "COMPLETED",
            "payload_hash": payload_hash,
            "response_json": '{"status":"ok","request_id":"old-intent-cache"}',
        }
    )
    redis_client.values[previous_key] = old_record
    client = _idempotent_client(monkeypatch, AnalysisService(), redis_client)
    response = _input_pattern_call(client, "old-intent-cache", request.prompt_text)
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert any(
        warning["code"] == "account_tier_restricted"
        for warning in response.json()["warnings"]
    )
    assert redis_client.values[previous_key] == old_record
    cached_response = json.loads(json.loads(redis_client.values[key])["response_json"])
    assert cached_response == response.json()


@pytest.mark.integration
def test_real_redis_unsupported_intent_warning_reuse(monkeypatch):
    from uuid import uuid4

    from app.services.analysis_service import AnalysisService

    host = os.getenv("SEARCH_IDEMPOTENCY_REDIS_TEST_HOST")
    if not host:
        pytest.skip("requires isolated live Redis")
    redis_client = RedisClient(
        Settings(
            search_idempotency_redis_host=host,
            search_idempotency_redis_port=int(
                os.getenv("SEARCH_IDEMPOTENCY_REDIS_TEST_PORT", "6380")
            ),
            search_idempotency_redis_password=os.getenv(
                "SEARCH_IDEMPOTENCY_REDIS_TEST_PASSWORD"
            ),
            search_idempotency_redis_database=int(
                os.getenv("SEARCH_IDEMPOTENCY_REDIS_TEST_DATABASE", "0")
            ),
        )
    )
    request_ids = [f"intent-test-{uuid4().hex}" for _ in range(2)]
    store = _store(redis_client)
    keys = [
        store.redis_key(f"chart-search:{request_id}:input-pattern", "input-pattern")
        for request_id in request_ids
    ]
    client = _idempotent_client(monkeypatch, AnalysisService(), redis_client)
    try:
        first = _input_pattern_call(client, request_ids[0], "RSI가 30 이하")
        retry = _input_pattern_call(client, request_ids[0], "RSI가 30 이하")
        assert first.status_code == retry.status_code == 200
        assert first.content == retry.content
        assert first.json()["status"] == "ok"
        assert any(
            warning["code"] == "account_tier_restricted"
            for warning in first.json()["warnings"]
        )
        record = json.loads(redis_client.raw_client.get(keys[0]))
        assert record["status"] == "COMPLETED"
        assert json.loads(record["response_json"]) == first.json()
        assert 0 < redis_client.raw_client.ttl(keys[0]) <= 3600
        changed = _input_pattern_call(client, request_ids[0], "RSI가 50 이하")
        assert changed.status_code == 409
        assert changed.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"
        new_request = _input_pattern_call(client, request_ids[1], "RSI가 50 이하")
        assert new_request.status_code == 200
        assert new_request.json()["status"] == "ok"
        assert any(
            warning["code"] == "account_tier_restricted"
            for warning in new_request.json()["warnings"]
        )
    finally:
        redis_client.raw_client.delete(
            *keys, *(store.account_tier_key(rid) for rid in request_ids)
        )
        redis_client.close()
        client.close()
