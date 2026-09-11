import asyncio
import io
import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from prometheus_client import generate_latest
from redis_idempotency_support import FakeRedisClient
from redis_idempotency_support import make_idempotency_store as _store
from test_progressive_idempotency import _input_pattern_call

import app.main as main
from app.contracts.search import (
    AnalysisSearchResponse,
    ResultSet,
    SearchResultsResponse,
)
from app.core.concurrency import SearchTaskRunner
from app.core.config import Settings
from app.core.deadline import search_operation_deadline
from app.core.monitoring import (
    SearchMonitoring,
    current_monitoring,
    measure_stage,
    monitoring_scope,
    observed_search,
)
from app.core.monitoring_logging import MonitoringJsonFormatter
from app.shared.enums import SearchStatus


@pytest.fixture
def monitored_app(monkeypatch):
    settings = Settings(
        app_env="test",
        search_repository_backend="memory",
        metadata_extractor_backend="heuristic",
        monitoring_enabled=True,
        monitoring_password="test-only-password",
    )
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    return main.create_app()


def sample(app, name, **labels):
    return app.state.monitoring.registry.get_sample_value(name, labels)


def test_metrics_are_opt_in(monkeypatch):
    monkeypatch.setattr(main, "get_settings", lambda: Settings())
    app = main.create_app()
    assert app.state.monitoring is None
    assert TestClient(app).get("/metrics").status_code == 404


def test_explicit_opencv_thread_setting_is_exposed_as_applied(monkeypatch):
    settings = Settings(
        app_env="test",
        search_repository_backend="memory",
        metadata_extractor_backend="heuristic",
        monitoring_enabled=True,
        monitoring_password="test-only-password",
        opencv_num_threads=1,
    )
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(main, "configure_opencv_threads", lambda value: value)

    app = main.create_app()

    assert app.state.applied_opencv_threads == 1
    assert (
        sample(
            app,
            "search_runtime_threads",
            runtime="opencv",
            component="global",
            setting="num_threads",
        )
        == 1
    )


def test_observed_runtime_thread_setting_is_structured_in_json_logs():
    monitoring = SearchMonitoring(
        Settings(
            search_repository_backend="memory",
            monitoring_json_logs=True,
        )
    )
    output = io.StringIO()
    handler = logging.StreamHandler(output)
    handler.setFormatter(MonitoringJsonFormatter(monitoring))
    monitoring.logger.addHandler(handler)

    monitoring.observe_runtime_threads(
        runtime="onnxruntime",
        component="det",
        setting="intra_op_num_threads",
        value=2,
    )

    row = json.loads(output.getvalue())
    assert row["message"] == "runtime thread setting observed"
    assert row["runtime"] == "onnxruntime"
    assert row["component"] == "det"
    assert row["setting"] == "intra_op_num_threads"
    assert row["value"] == 2


@pytest.mark.parametrize("password", [None, "", "   "])
def test_enabled_metrics_require_credentials(password):
    with pytest.raises(ValueError, match="MONITORING_PASSWORD"):
        Settings(monitoring_enabled=True, monitoring_password=password)
    assert "private-value" not in repr(Settings(monitoring_password="private-value"))


def test_metrics_auth_and_health_exclusion(monitored_app):
    client = TestClient(monitored_app)
    assert client.get("/metrics").status_code == 401
    assert client.get("/metrics", auth=("prometheus", "wrong")).status_code == 401
    assert (
        client.get("/metrics", headers={"Authorization": "Basic ???"}).status_code
        == 401
    )
    assert client.get("/api/v1/health").status_code == 200
    assert client.get("/api/v1/health/readiness").status_code == 200
    response = client.get("/metrics", auth=("prometheus", "test-only-password"))
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert "search_worker_limit 4.0" in response.text
    assert "search_http_requests_total{" not in response.text
    assert "test-only-password" not in response.text
    assert "/metrics" not in monitored_app.openapi()["paths"]


def test_http_domain_statuses_and_sensitive_fields(monitored_app):
    client = TestClient(monitored_app)
    response = client.post(
        "/api/v1/analysis/search",
        json={
            "request_id": "req-observe",
            "prompt_text": "private prompt sentinel",
        },
    )
    assert response.status_code == 200
    assert response.json()["status"] == "needs_clarification"
    assert (
        sample(
            monitored_app,
            "search_http_requests_total",
            method="POST",
            route="/api/v1/analysis/search",
            status="200",
        )
        == 1
    )
    assert (
        sample(
            monitored_app,
            "search_operations_total",
            flow="integrated",
            status="needs_clarification",
        )
        == 1
    )
    assert sample(monitored_app, "search_workers_active") == 0
    assert sample(monitored_app, "search_http_requests_in_progress") == 0
    assert sample(monitored_app, "search_worker_queue_duration_seconds_count") == 1
    assert sample(
        monitored_app,
        "search_http_response_size_bytes_sum",
        route="/api/v1/analysis/search",
    ) == len(response.content)
    text = generate_latest(monitored_app.state.monitoring.registry).decode()
    assert "private prompt sentinel" not in text
    assert "req-observe" not in text
    assert current_monitoring() is None


def test_validation_errors_do_not_execute_search(monitored_app):
    assert (
        TestClient(monitored_app).post("/api/v1/analysis/search", json={}).status_code
        == 422
    )
    text = generate_latest(monitored_app.state.monitoring.registry).decode()
    assert 'status="422"' in text
    assert "search_operations_total{" not in text


def test_unknown_paths_and_methods_have_bounded_labels(monitored_app):
    client = TestClient(monitored_app)
    for i in range(20):
        assert (
            client.request(f"CUSTOM{i}", f"/private/{i}?token=secret").status_code
            == 404
        )
    assert (
        sample(
            monitored_app,
            "search_http_requests_total",
            method="OTHER",
            route="__unmatched__",
            status="404",
        )
        == 20
    )
    text = generate_latest(monitored_app.state.monitoring.registry).decode()
    assert "/private/" not in text and "secret" not in text


def test_unhandled_exceptions_count_and_reraise(monitored_app):
    @monitored_app.get("/test-error")
    async def failure():
        raise RuntimeError("private exception sentinel")

    with TestClient(monitored_app, raise_server_exceptions=False) as client:
        assert client.get("/test-error").status_code == 500
    assert (
        sample(
            monitored_app,
            "search_http_requests_total",
            method="GET",
            route="/test-error",
            status="500",
        )
        == 1
    )
    assert sample(monitored_app, "search_http_requests_in_progress") == 0
    assert (
        sample(
            monitored_app, "search_http_response_size_bytes_count", route="/test-error"
        )
        is None
    )


def test_app_registries_are_isolated(monitored_app):
    other = main.create_app()
    TestClient(monitored_app).get("/")
    assert (
        sample(
            other, "search_http_requests_total", method="GET", route="/", status="200"
        )
        is None
    )


def test_cached_progressive_http_attempt_does_not_reexecute(monitored_app):
    monitored_app.state.search_idempotency_store = _store()
    client = TestClient(monitored_app)
    first = _input_pattern_call(client)
    second = _input_pattern_call(client)
    assert first.status_code == second.status_code == 200
    assert first.content == second.content
    assert (
        sample(
            monitored_app,
            "search_http_requests_total",
            method="POST",
            route="/api/v1/searches/input-pattern",
            status="200",
        )
        == 2
    )
    assert (
        sample(
            monitored_app, "search_operations_total", flow="input-pattern", status="ok"
        )
        == 1
    )
    assert (
        sample(
            monitored_app,
            "search_idempotency_events_total",
            stage="input-pattern",
            outcome="acquired",
        )
        == 1
    )
    assert (
        sample(
            monitored_app,
            "search_idempotency_events_total",
            stage="input-pattern",
            outcome="completed",
        )
        == 1
    )
    assert _input_pattern_call(client, prompt="different").status_code == 409
    assert (
        sample(
            monitored_app,
            "search_idempotency_events_total",
            stage="input-pattern",
            outcome="key_reused",
        )
        == 1
    )


@pytest.mark.parametrize("failure", ["fail_claim", "fail_complete"])
def test_store_failure_separates_http_and_operation_outcomes(monitored_app, failure):
    redis = FakeRedisClient()
    setattr(redis, failure, True)
    monitored_app.state.search_idempotency_store = _store(redis)
    response = _input_pattern_call(TestClient(monitored_app))
    assert response.status_code == 503
    assert (
        sample(
            monitored_app,
            "search_idempotency_events_total",
            stage="input-pattern",
            outcome="store_unavailable",
        )
        == 1
    )
    expected = None if failure == "fail_claim" else 1
    assert (
        sample(
            monitored_app, "search_operations_total", flow="input-pattern", status="ok"
        )
        == expected
    )


def test_missing_redis_is_observed_without_execution(monitored_app):
    response = _input_pattern_call(TestClient(monitored_app))
    assert response.status_code == 503
    assert (
        sample(
            monitored_app,
            "search_idempotency_events_total",
            stage="input-pattern",
            outcome="store_unavailable",
        )
        == 1
    )
    assert (
        "search_operations_total{"
        not in generate_latest(monitored_app.state.monitoring.registry).decode()
    )


def test_domain_failure_and_stage_error_remain_distinct(monitored_app):
    monitoring = monitored_app.state.monitoring

    @observed_search("integrated")
    def operation():
        try:
            with measure_stage("candidate_search"):
                raise ValueError("private exception sentinel")
        except ValueError:
            return AnalysisSearchResponse(
                status=SearchStatus.FAILED, request_id="req-failed"
            )

    with monitoring_scope(monitoring):
        result = operation()
    assert result.status == SearchStatus.FAILED
    assert (
        sample(
            monitored_app, "search_operations_total", flow="integrated", status="failed"
        )
        == 1
    )
    assert (
        sample(
            monitored_app,
            "search_stage_duration_seconds_count",
            flow="integrated",
            stage="candidate_search",
            outcome="error",
        )
        == 1
    )


def test_progressive_result_counts_use_nested_result_set(monitored_app):
    @observed_search("results")
    def operation():
        return SearchResultsResponse(
            status=SearchStatus.NOT_FOUND,
            request_id="req-empty",
            result_set=ResultSet(status="not_found", resultCount=0),
        )

    with monitoring_scope(monitored_app.state.monitoring):
        operation()
    assert sample(monitored_app, "search_results_count_count", flow="results") == 1
    assert sample(monitored_app, "search_results_count_sum", flow="results") == 0


def test_worker_context_and_gauge_survive_caller_cancellation(monitored_app):
    monitoring = monitored_app.state.monitoring
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def operation():
        assert current_monitoring() is monitoring
        started.set()
        assert release.wait(3)
        finished.set()

    async def run():
        with monitoring_scope(monitoring):
            task = asyncio.create_task(
                SearchTaskRunner(1).run(operation, trace_id="req-cancel")
            )
            while not started.is_set():
                await asyncio.sleep(0.001)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            assert sample(monitored_app, "search_workers_active") == 1
            release.set()
            while sample(monitored_app, "search_workers_active"):
                await asyncio.sleep(0.001)

    try:
        asyncio.run(run())
    finally:
        release.set()
    assert finished.wait(3)
    assert sample(monitored_app, "search_workers_active") == 0
    assert current_monitoring() is None


def test_json_events_match_alloy_and_isolate_concurrent_ids(monitored_app):
    monitoring = SearchMonitoring(
        replace(monitored_app.state.settings, monitoring_json_logs=True)
    )
    output = io.StringIO()
    handler = logging.StreamHandler(output)
    handler.setFormatter(MonitoringJsonFormatter(monitoring))
    monitoring.logger.addHandler(handler)

    def execute(i):
        with (
            monitoring_scope(monitoring),
            search_operation_deadline(3, request_id=f"req-{i}"),
        ):
            with measure_stage("candidate_search"):
                pass

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(execute, range(16)))
    rows = [json.loads(line) for line in output.getvalue().splitlines()]
    assert {row["request_id"] for row in rows} == {f"req-{i}" for i in range(16)}
    assert all(
        row["service"] == "search-engine"
        and row["level"] == "INFO"
        and row["@timestamp"].endswith("+00:00")
        for row in rows
    )
    assert current_monitoring() is None


def test_json_file_and_http_events_do_not_capture_payload(monkeypatch, tmp_path):
    path = tmp_path / "search-engine.json"
    settings = Settings(
        search_repository_backend="memory",
        metadata_extractor_backend="heuristic",
        monitoring_json_logs=True,
        monitoring_log_file=str(path),
    )
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    app = main.create_app()
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/analysis/search?token=private-query",
            json={"request_id": "req-logs", "prompt_text": "private-prompt"},
            headers={"Authorization": "Bearer private-token"},
        )
        assert response.status_code == 200
        assert client.get("/metrics").status_code == 404
    text = path.read_text(encoding="utf-8")
    rows = [json.loads(line) for line in text.splitlines()]
    assert any(
        row.get("request_id") == "req-logs"
        and row["message"] == "http request completed"
        for row in rows
    )
    assert not any(
        value in text for value in ["private-query", "private-prompt", "private-token"]
    )


def test_logging_failure_does_not_change_search_result(monitored_app):
    monitoring = SearchMonitoring(
        replace(monitored_app.state.settings, monitoring_json_logs=True)
    )

    class FailedOutput(logging.Handler):
        def emit(self, record):
            raise OSError("output unavailable")

    monitoring.logger.addHandler(FailedOutput())

    @observed_search("integrated")
    def operation():
        return AnalysisSearchResponse(
            status=SearchStatus.NOT_FOUND, request_id="req-logging"
        )

    with monitoring_scope(monitoring):
        assert operation().status == SearchStatus.NOT_FOUND


def test_unsupported_multiprocess_settings_fail_explicitly(monkeypatch):
    monkeypatch.setenv("WEB_CONCURRENCY", "2")
    with pytest.raises(ValueError, match="one worker"):
        SearchMonitoring(Settings())
    monkeypatch.setenv("WEB_CONCURRENCY", "1")
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", "unused")
    with pytest.raises(ValueError, match="one worker"):
        SearchMonitoring(Settings())


def test_effective_route_prefix_and_path_parameters(monitored_app, monkeypatch):
    from fastapi import APIRouter

    settings = replace(monitored_app.state.settings, api_prefix="/internal/v2")
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    app = main.create_app()
    router = APIRouter()

    @router.get("/items/{item_id}")
    async def item(item_id: str):
        return {"ok": True}

    app.include_router(router, prefix="/custom")
    client = TestClient(app)
    assert (
        client.post(
            "/internal/v2/analysis/search", json={"request_id": "req-prefix"}
        ).status_code
        == 200
    )
    for value in ["private-one", "private-two"]:
        assert client.get(f"/custom/items/{value}").status_code == 200
    assert (
        sample(
            app,
            "search_http_requests_total",
            method="POST",
            route="/internal/v2/analysis/search",
            status="200",
        )
        == 1
    )
    assert (
        sample(
            app,
            "search_http_requests_total",
            method="GET",
            route="/custom/items/{item_id}",
            status="200",
        )
        == 2
    )
    assert "private-one" not in generate_latest(app.state.monitoring.registry).decode()


def test_concurrent_progressive_duplicates_count_one_operation(monitored_app):
    from app.contracts.search import InputPatternResponse

    started = threading.Event()
    release = threading.Event()

    class Service:
        @observed_search("input-pattern")
        def extract_input_pattern(self, request, image_bytes=None, image_filename=None):
            started.set()
            assert release.wait(3)
            return InputPatternResponse(
                status=SearchStatus.NEEDS_CLARIFICATION, request_id=request.request_id
            )

    monitored_app.state.analysis_service = Service()
    monitored_app.state.search_idempotency_store = _store()
    client = TestClient(monitored_app)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(_input_pattern_call, client)
        try:
            assert started.wait(3)
            assert _input_pattern_call(client).status_code == 409
            assert sample(monitored_app, "search_workers_active") == 1
        finally:
            release.set()
        assert first.result(3).status_code == 200
    assert (
        sample(
            monitored_app,
            "search_operations_total",
            flow="input-pattern",
            status="needs_clarification",
        )
        == 1
    )
    assert (
        sample(
            monitored_app,
            "search_idempotency_events_total",
            stage="input-pattern",
            outcome="in_progress",
        )
        == 1
    )
    assert (
        sample(
            monitored_app, "search_progressive_errors_total", code="REQUEST_IN_PROGRESS"
        )
        == 1
    )
    assert sample(monitored_app, "search_workers_active") == 0


def test_contract_rejection_is_observed_before_execution(monitored_app):
    from app.api.progressive import progressive_exception_response
    from app.application.progressive.progressive_search import (
        ProgressiveSearchContractError,
    )

    with monitoring_scope(monitored_app.state.monitoring):
        response = progressive_exception_response(
            ProgressiveSearchContractError("FEATURE_VERSION_MISMATCH", "incompatible"),
            5,
        )
    assert response.status_code == 409
    assert (
        sample(
            monitored_app,
            "search_progressive_errors_total",
            code="FEATURE_VERSION_MISMATCH",
        )
        == 1
    )
    assert (
        "search_operations_total{"
        not in generate_latest(monitored_app.state.monitoring.registry).decode()
    )


def test_http_cancellation_restores_gauge_without_replacing_cancellation(monitored_app):
    from app.api.monitoring import MonitoringMiddleware

    async def scenario():
        started = asyncio.Event()

        async def app(scope, receive, send):
            started.set()
            await asyncio.Event().wait()

        async def unused(*args):
            raise AssertionError("unexpected I/O")

        middleware = MonitoringMiddleware(app, monitored_app.state.monitoring, [])
        task = asyncio.create_task(
            middleware(
                {"type": "http", "path": "/wait", "method": "GET"}, unused, unused
            )
        )
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert sample(monitored_app, "search_http_requests_in_progress") == 0
    assert (
        sample(
            monitored_app,
            "search_http_requests_total",
            method="GET",
            route="__unmatched__",
            status="499",
        )
        == 1
    )


def test_json_failure_events_exclude_exception_text_and_unsafe_ids(monitored_app):
    monitoring = SearchMonitoring(
        replace(monitored_app.state.settings, monitoring_json_logs=True)
    )
    output = io.StringIO()
    handler = logging.StreamHandler(output)
    handler.setFormatter(MonitoringJsonFormatter(monitoring))
    monitoring.logger.addHandler(handler)

    @observed_search("integrated")
    def operation():
        raise RuntimeError("private-exception")

    with (
        monitoring_scope(monitoring),
        search_operation_deadline(3, request_id="private-id\nline"),
    ):
        with pytest.raises(RuntimeError, match="private-exception"):
            operation()
    row = json.loads(output.getvalue())
    assert row["level"] == "ERROR"
    assert row["error_type"] == "RuntimeError"
    assert "request_id" not in row
    assert "private-" not in output.getvalue()


@pytest.mark.parametrize(
    ("app_env", "expected"),
    [
        ("local", "local"),
        ("test", "test"),
        ("development", "dev"),
        ("staging", "staging"),
        ("production", "prod"),
    ],
)
def test_log_environment_defaults_preserve_existing_contract(app_env, expected):
    monitoring = SearchMonitoring(
        Settings(app_env=app_env, search_repository_backend="memory")
    )
    record = logging.LogRecord(
        "search.monitoring", logging.INFO, "", 0, "event", (), None
    )
    row = json.loads(MonitoringJsonFormatter(monitoring).format(record))
    assert row["environment"] == expected
    assert row["instance"] == "unknown"
    assert row["deployment_slot"] == "unknown"


def test_deployment_log_identity_and_metrics_remain_separate(monkeypatch, capsys):
    settings = Settings(
        app_env="production",
        search_repository_backend="memory",
        metadata_extractor_backend="heuristic",
        monitoring_enabled=True,
        monitoring_password="test-only-password",
        monitoring_json_logs=True,
        monitoring_environment="prod-eu",
        monitoring_instance="search-engine-green",
        deployment_slot="green",
    )
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    with TestClient(main.create_app()) as client:
        assert (
            client.post(
                "/api/v1/analysis/search", json={"request_id": "req-deployment"}
            ).status_code
            == 200
        )
        metrics = client.get("/metrics", auth=("prometheus", "test-only-password")).text
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert rows
    assert all(
        row["environment"] == "prod-eu"
        and row["instance"] == "search-engine-green"
        and row["deployment_slot"] == "green"
        and row["service"] == "search-engine"
        for row in rows
    )
    assert settings.app_env == "production"
    assert settings.monitoring_log_file is None
    assert "environment=" not in metrics
    assert "instance=" not in metrics
    assert "deployment_slot=" not in metrics
