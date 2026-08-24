from fastapi import APIRouter, Request, Response, status

from app import __version__
from app.repositories.postgres import PostgresConnectionFactory
from app.schemas.health import HealthResponse, ReadinessResponse

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse)
async def health_check(request: Request) -> HealthResponse:
    settings = request.app.state.settings
    return HealthResponse(
        status="ok",
        service=settings.app_name,
        environment=settings.app_env,
        version=__version__,
    )


@router.get(
    "/health/readiness",
    response_model=ReadinessResponse,
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ReadinessResponse}},
)
async def readiness_check(
    request: Request,
    response: Response,
) -> ReadinessResponse:
    settings = request.app.state.settings
    database_status = "not_configured"
    if settings.database_url:
        try:
            with PostgresConnectionFactory(settings).connect() as connection:
                connection.execute("select 1").fetchone()
            database_status = "ok"
        except Exception:
            database_status = "unreachable"

    redis_status = "not_configured"
    redis_client = request.app.state.search_idempotency_redis_client
    if redis_client is not None:
        try:
            if not redis_client.ping():
                raise RuntimeError("Redis ping returned a false value")
            redis_status = "ok"
        except Exception:
            redis_status = "unreachable"

    readiness_status = (
        "failed"
        if "unreachable" in {database_status, redis_status}
        else "ok"
    )
    if readiness_status == "failed":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadinessResponse(
        status=readiness_status,
        service=settings.app_name,
        version=__version__,
        database=database_status,
        redis=redis_status,
    )
