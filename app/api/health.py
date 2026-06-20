from fastapi import APIRouter
from fastapi import status
from fastapi.responses import JSONResponse

from app.core.config import get_settings
from app.repositories.postgres import PostgresConnectionFactory

router = APIRouter(tags=["health"])


@router.get("/health")
async def health_check() -> dict[str, str]:
    settings = get_settings()
    return {
        "status": "ok",
        "service": settings.app_name,
        "environment": settings.app_env,
    }


@router.get("/health/readiness", response_model=None)
async def readiness_check():
    settings = get_settings()
    if not settings.database_url:
        return {
            "status": "ok",
            "service": settings.app_name,
            "database": "not_configured",
        }

    try:
        with PostgresConnectionFactory(settings).connect() as connection:
            connection.execute("select 1").fetchone()
    except Exception:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "status": "failed",
                "service": settings.app_name,
                "database": "unreachable",
            },
        )

    return {
        "status": "ok",
        "service": settings.app_name,
        "database": "ok",
    }
