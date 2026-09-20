"""Request-scoped, process-local metrics; no network I/O in the search path."""

import logging
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from time import perf_counter
from typing import ParamSpec, TypeVar

from prometheus_client import (
    CollectorRegistry,
    Counter,
    Gauge,
    GCCollector,
    Histogram,
    PlatformCollector,
    ProcessCollector,
)

from app.core.config import Settings
from app.core.deadline import current_request_id
from app.shared.enums import SearchStatus, WarningCode

P = ParamSpec("P")
R = TypeVar("R")
_current: ContextVar["SearchMonitoring | None"] = ContextVar("monitoring", default=None)
_flow: ContextVar[str] = ContextVar("monitoring_flow", default="other")
DURATION_BUCKETS = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1,
    2,
    5,
    10,
    20,
    30,
    60,
    120,
)


class SearchMonitoring:
    def __init__(self, settings: Settings) -> None:
        if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
            raise ValueError(
                "Monitoring currently requires one worker per scrape target; PROMETHEUS_MULTIPROC_DIR is not supported"
            )
        if int(os.environ.get("WEB_CONCURRENCY", "1")) != 1:
            raise ValueError(
                "Monitoring currently requires WEB_CONCURRENCY=1 and one worker per scrape target"
            )
        self.settings = settings
        self.registry = CollectorRegistry()
        ProcessCollector(registry=self.registry)
        GCCollector(registry=self.registry)
        PlatformCollector(registry=self.registry)
        self.logger = logging.Logger("search.monitoring", level=logging.INFO)
        self.logger.propagate = False
        self.logger.addHandler(logging.NullHandler())
        self.http_requests = Counter(
            "search_http_requests_total",
            "Completed HTTP attempts, including retries.",
            ("method", "route", "status"),
            registry=self.registry,
        )
        self.http_duration = Histogram(
            "search_http_request_duration_seconds",
            "HTTP attempt duration including queue time.",
            ("method", "route"),
            buckets=DURATION_BUCKETS,
            registry=self.registry,
        )
        self.response_bytes = Histogram(
            "search_http_response_size_bytes",
            "Completed response body bytes before proxy compression.",
            ("route",),
            buckets=(1024, 8192, 65536, 262144, 1048576, 4194304, 16777216),
            registry=self.registry,
        )
        self.http_active = Gauge(
            "search_http_requests_in_progress",
            "HTTP attempts currently handled by this process.",
            registry=self.registry,
        )
        self.operations = Counter(
            "search_operations_total",
            "Actual search operations; excludes cached response reuse.",
            ("flow", "status"),
            registry=self.registry,
        )
        self.operation_duration = Histogram(
            "search_operation_duration_seconds",
            "Actual search duration; excludes queue and idempotency.",
            ("flow", "status"),
            buckets=DURATION_BUCKETS,
            registry=self.registry,
        )
        self.stage_duration = Histogram(
            "search_stage_duration_seconds",
            "Nested stage durations; do not sum overlapping stages.",
            ("flow", "stage", "outcome"),
            buckets=DURATION_BUCKETS,
            registry=self.registry,
        )
        self.idempotency_events = Counter(
            "search_idempotency_events_total",
            "Claim decisions and ownership/store failures.",
            ("stage", "outcome"),
            registry=self.registry,
        )
        self.progressive_errors = Counter(
            "search_progressive_errors_total",
            "Progressive HTTP error codes, including pre-execution validation.",
            ("code",),
            registry=self.registry,
        )
        self.postgres_connection_events = Counter(
            "search_postgres_connection_events_total",
            "PostgreSQL read retries, recoveries and final connection failures.",
            ("outcome", "error_type", "retry_attempt", "operation"),
            registry=self.registry,
        )
        self.warnings = Counter(
            "search_warnings_total",
            "Distinct warning codes per actual operation response.",
            ("flow", "code"),
            registry=self.registry,
        )
        self.candidates = Histogram(
            "search_candidates_count",
            "Candidates returned by candidate search before reranking.",
            buckets=(0, 1, 5, 10, 25, 50, 100, 250, 500, 1000),
            registry=self.registry,
        )
        self.results = Histogram(
            "search_results_count",
            "Results returned by actual result-producing operations.",
            ("flow",),
            buckets=(0, 1, 5, 10, 25, 50, 100),
            registry=self.registry,
        )
        self.workers_active = Gauge(
            "search_workers_active",
            "Blocking worker calls currently executing, including idempotency.",
            registry=self.registry,
        )
        self.worker_limit = Gauge(
            "search_worker_limit",
            "Configured blocking search concurrency per process.",
            registry=self.registry,
        )
        self.worker_limit.set(settings.search_max_concurrency)
        self.ocr_engine_pool_size = Gauge(
            "search_ocr_engine_pool_size",
            "Configured independent RapidOCR engine slots per process.",
            registry=self.registry,
        )
        self.ocr_engine_pool_size.set(settings.ocr_engine_pool_size)
        self.ocr_engines_active = Gauge(
            "search_ocr_engines_active",
            "RapidOCR engine slots currently checked out by search calls.",
            registry=self.registry,
        )
        self.queue_duration = Histogram(
            "search_worker_queue_duration_seconds",
            "Queue wait for calls that reach a worker.",
            buckets=DURATION_BUCKETS,
            registry=self.registry,
        )
        self.runtime_threads = Gauge(
            "search_runtime_threads",
            "Observed native runtime thread settings in the active process.",
            ("runtime", "component", "setting"),
            registry=self.registry,
        )

    def observe_runtime_threads(
        self,
        *,
        runtime: str,
        component: str,
        setting: str,
        value: int,
    ) -> None:
        self.runtime_threads.labels(runtime, component, setting).set(value)
        self.event(
            "runtime thread setting observed",
            runtime=runtime,
            component=component,
            setting=setting,
            value=value,
        )

    def event(self, message: str, **fields: object) -> None:
        if self.settings.monitoring_json_logs:
            try:
                status = fields.get("status")
                failed = fields.get("outcome") in {
                    "error",
                    "failed",
                    "store_unavailable",
                    "completion_lost",
                } or (isinstance(status, int) and status >= 500)
                level = logging.ERROR if failed else logging.INFO
                self.logger.log(
                    level, message, extra={"request_id": current_request_id(), **fields}
                )
            except Exception:
                # Telemetry output failure must not replace a search result/error.
                pass

    def close(self) -> None:
        for handler in self.logger.handlers[:]:
            self.logger.removeHandler(handler)
            handler.close()


def current_monitoring() -> SearchMonitoring | None:
    return _current.get()


def record_runtime_threads(
    *, runtime: str, component: str, setting: str, value: int
) -> None:
    monitoring = current_monitoring()
    if monitoring is not None:
        monitoring.observe_runtime_threads(
            runtime=runtime,
            component=component,
            setting=setting,
            value=value,
        )


def record_ocr_engine_active(delta: int) -> None:
    monitoring = current_monitoring()
    if monitoring is not None:
        monitoring.ocr_engines_active.inc(delta)


@contextmanager
def monitoring_scope(monitoring: SearchMonitoring) -> Iterator[None]:
    token = _current.set(monitoring)
    try:
        yield
    finally:
        _current.reset(token)


@contextmanager
def measure_stage(stage: str) -> Iterator[None]:
    monitoring = current_monitoring()
    if monitoring is None:
        yield
        return
    started = perf_counter()
    outcome = "ok"
    error_type = None
    try:
        yield
    except BaseException as exc:
        outcome = "error" if isinstance(exc, Exception) else "cancelled"
        error_type = type(exc).__name__
        raise
    finally:
        elapsed = perf_counter() - started
        monitoring.stage_duration.labels(_flow.get(), stage, outcome).observe(elapsed)
        monitoring.event(
            "search stage completed",
            stage=stage,
            flow=_flow.get(),
            outcome=outcome,
            elapsed_ms=round(elapsed * 1000, 3),
            error_type=error_type,
        )


def observed_stage(stage: str) -> Callable[[Callable[P, R]], Callable[P, R]]:
    def decorate(function: Callable[P, R]) -> Callable[P, R]:
        @wraps(function)
        def wrapped(*args: P.args, **kwargs: P.kwargs) -> R:
            with measure_stage(stage):
                return function(*args, **kwargs)

        return wrapped

    return decorate


def observed_search(flow: str) -> Callable[[Callable[P, R]], Callable[P, R]]:
    def decorate(function: Callable[P, R]) -> Callable[P, R]:
        @wraps(function)
        def wrapped(*args: P.args, **kwargs: P.kwargs) -> R:
            monitoring = current_monitoring()
            if monitoring is None:
                return function(*args, **kwargs)
            token = _flow.set(flow)
            started = perf_counter()
            status = "error"
            error_type = None
            codes: set[str] = set()
            try:
                result = function(*args, **kwargs)
                value = getattr(result, "status", None)
                status = value.value if isinstance(value, SearchStatus) else "unknown"
                codes = {
                    warning.code.value
                    for warning in getattr(result, "warnings", ())
                    if isinstance(warning.code, WarningCode)
                }
                for code in codes:
                    monitoring.warnings.labels(flow, code).inc()
                if flow in {"integrated", "results"} and status in {"ok", "not_found"}:
                    result_set = getattr(result, "result_set", None)
                    results = (
                        result_set.results
                        if result_set is not None
                        else getattr(result, "results", ())
                    )
                    monitoring.results.labels(flow).observe(len(results))
                return result
            except BaseException as exc:
                status = "error" if isinstance(exc, Exception) else "cancelled"
                error_type = type(exc).__name__
                raise
            finally:
                elapsed = perf_counter() - started
                monitoring.operations.labels(flow, status).inc()
                monitoring.operation_duration.labels(flow, status).observe(elapsed)
                monitoring.event(
                    "search operation completed",
                    flow=flow,
                    outcome=status,
                    warning_codes=sorted(codes),
                    elapsed_ms=round(elapsed * 1000, 3),
                    error_type=error_type,
                )
                _flow.reset(token)

        return wrapped

    return decorate


def record_idempotency(stage: str, outcome: str) -> None:
    monitoring = current_monitoring()
    if monitoring is not None:
        bounded_stage = stage if stage in {"input-pattern", "results"} else "other"
        monitoring.idempotency_events.labels(bounded_stage, outcome).inc()
        monitoring.event("idempotency event", stage=bounded_stage, outcome=outcome)


def record_progressive_error(code: str) -> None:
    monitoring = current_monitoring()
    if monitoring is None:
        return
    known_codes = {
        "IDEMPOTENCY_KEY_REQUIRED",
        "INVALID_IDEMPOTENCY_KEY",
        "REQUEST_IN_PROGRESS",
        "IDEMPOTENCY_KEY_REUSED",
        "IDEMPOTENCY_STORE_UNAVAILABLE",
        "FEATURE_VERSION_MISMATCH",
        "CONTEXT_SCHEMA_VERSION_MISMATCH",
        "SEARCH_OPTIONS_MISMATCH",
        "ACCOUNT_TIER_MISMATCH",
        "ACCOUNT_TIER_CONTEXT_MISSING",
    }
    monitoring.progressive_errors.labels(code if code in known_codes else "OTHER").inc()


def record_postgres_connection_event(
    *,
    outcome: str,
    error_type: str,
    retry_attempt: int,
    operation_name: str,
) -> None:
    monitoring = current_monitoring()
    if monitoring is None:
        return
    monitoring.postgres_connection_events.labels(
        outcome,
        error_type,
        str(retry_attempt),
        operation_name,
    ).inc()
    monitoring.event(
        "postgres read connection event",
        outcome=outcome,
        error_type=error_type,
        retry_attempt=retry_attempt,
        operation=operation_name,
    )
