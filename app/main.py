from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import __version__
from app.adapters.idempotency import RedisIdempotencyStore
from app.adapters.openai_client import OpenAIClient
from app.adapters.postgres import PostgresConnectionFactory
from app.adapters.redis import RedisClient
from app.api.analysis import router as analysis_router
from app.api.analysis import searches_router
from app.api.health import router as health_router
from app.api.monitoring import MonitoringMiddleware, monitoring_router
from app.application.bootstrap import create_analysis_service
from app.core.concurrency import SearchTaskRunner
from app.core.config import Settings, get_settings
from app.core.monitoring import SearchMonitoring
from app.core.monitoring_logging import start_monitoring_logging
from app.core.native_runtime import configure_opencv_threads


@asynccontextmanager
async def _lifespan(app: FastAPI):
    redis_client = app.state.search_idempotency_redis_client
    openai_client = app.state.openai_client
    postgres_connection_factory = app.state.postgres_connection_factory
    try:
        if app.state.monitoring is not None:
            start_monitoring_logging(app.state.monitoring)
        if postgres_connection_factory is not None:
            postgres_connection_factory.open()
        if redis_client is not None:
            redis_client.open()
        if openai_client is not None:
            openai_client.open()
        yield
    finally:
        if app.state.monitoring is not None:
            app.state.monitoring.close()
        if openai_client is not None:
            openai_client.close()
        if redis_client is not None:
            redis_client.close()
        if postgres_connection_factory is not None:
            postgres_connection_factory.close()


def _uses_openai(settings: Settings) -> bool:
    return bool(
        settings.openai_api_key
        and (
            settings.metadata_extractor_backend in {"hybrid", "openai"}
            or settings.search_intent_resolver_backend == "openai"
        )
    )


def _uses_postgres(settings: Settings) -> bool:
    return settings.search_repository_backend == "postgres" or (
        settings.search_repository_backend == "auto"
        and settings.database_url is not None
    )


def create_app() -> FastAPI:
    settings = get_settings()
    applied_opencv_threads = configure_opencv_threads(settings.opencv_num_threads)

    app = FastAPI(
        title=settings.app_name,
        version=__version__,
        docs_url="/docs",
        redoc_url="/redoc",
        lifespan=_lifespan,
    )
    app.state.search_task_runner = SearchTaskRunner(settings.search_max_concurrency)
    app.state.settings = settings
    app.state.applied_opencv_threads = applied_opencv_threads
    app.state.monitoring = None
    if settings.monitoring_enabled or settings.monitoring_json_logs:
        monitoring = SearchMonitoring(settings)
        if applied_opencv_threads is not None:
            monitoring.observe_runtime_threads(
                runtime="opencv",
                component="global",
                setting="num_threads",
                value=applied_opencv_threads,
            )
        app.state.monitoring = monitoring
        app.add_middleware(
            MonitoringMiddleware, monitoring=monitoring, routes=app.routes
        )
        if settings.monitoring_enabled:
            app.include_router(monitoring_router(monitoring))
    app.state.postgres_connection_factory = None
    if _uses_postgres(settings):
        app.state.postgres_connection_factory = PostgresConnectionFactory(settings)
    app.state.openai_client = None
    if _uses_openai(settings):
        assert settings.openai_api_key is not None
        app.state.openai_client = OpenAIClient(
            settings.openai_api_key,
            settings.openai_request_timeout_seconds,
        )
    app.state.analysis_service = create_analysis_service(
        settings,
        openai_client=app.state.openai_client,
        postgres_connection_factory=app.state.postgres_connection_factory,
    )
    app.state.search_idempotency_redis_client = None
    app.state.search_idempotency_store = None
    if settings.search_idempotency_redis_host:
        redis_client = RedisClient(settings)
        app.state.search_idempotency_redis_client = redis_client
        app.state.search_idempotency_store = RedisIdempotencyStore(
            redis_client,
            key_prefix=settings.search_idempotency_redis_key_prefix,
            in_progress_ttl_seconds=settings.search_idempotency_in_progress_ttl_seconds,
            completed_ttl_seconds=settings.search_idempotency_completed_ttl_seconds,
        )

    app.include_router(health_router, prefix=settings.api_prefix)
    app.include_router(analysis_router, prefix=settings.api_prefix)
    app.include_router(searches_router, prefix=settings.api_prefix)

    @app.get("/", tags=["root"])
    async def root() -> dict[str, str]:
        return {
            "service": settings.app_name,
            "environment": settings.app_env,
            "version": __version__,
            "docs": "/docs",
            "health": f"{settings.api_prefix}/health",
        }

    return app


app = create_app()
