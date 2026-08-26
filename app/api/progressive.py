from fastapi import Request
from starlette.responses import JSONResponse

from app.core.idempotency import (
    IdempotencyCompletionLost,
    IdempotencyKeyReused,
    IdempotencyRequestInProgress,
    IdempotencyStoreUnavailable,
)
from app.schemas.analysis import ProgressiveErrorDetail, ProgressiveErrorResponse
from app.services.progressive_search import ProgressiveSearchContractError

PROGRESSIVE_ERROR_RESPONSES = {
    400: {
        "model": ProgressiveErrorResponse,
        "description": "Invalid idempotency contract",
    },
    409: {
        "model": ProgressiveErrorResponse,
        "description": "Retry or progressive contract conflict",
    },
    503: {
        "model": ProgressiveErrorResponse,
        "description": "Idempotency store unavailable",
    },
}


def resolve_idempotency_key(
    request: Request,
    request_id: str,
    stage: str,
) -> tuple[str | None, JSONResponse | None]:
    value = request.headers.get("Idempotency-Key")
    settings = request.app.state.settings
    if not value:
        if settings.search_idempotency_required:
            return None, error_response(
                400,
                "IDEMPOTENCY_KEY_REQUIRED",
                "Idempotency-Key is required for progressive search requests.",
            )
        return None, None
    expected = f"chart-search:{request_id}:{stage}"
    if value != expected:
        return None, error_response(
            400,
            "INVALID_IDEMPOTENCY_KEY",
            "Idempotency-Key does not match request_id and search stage.",
        )
    return value, None


def progressive_exception_response(
    exc: Exception, retry_after_seconds: int
) -> JSONResponse | None:
    if isinstance(exc, ProgressiveSearchContractError):
        return error_response(409, exc.code, exc.message)
    if isinstance(exc, IdempotencyRequestInProgress):
        return error_response(
            409,
            "REQUEST_IN_PROGRESS",
            "The same search stage is already running.",
            retry_after=retry_after_seconds,
        )
    if isinstance(exc, IdempotencyKeyReused):
        return error_response(
            409,
            "IDEMPOTENCY_KEY_REUSED",
            "Idempotency-Key was already used with a different request payload.",
        )
    if isinstance(exc, (IdempotencyStoreUnavailable, IdempotencyCompletionLost)):
        return error_response(
            503,
            "IDEMPOTENCY_STORE_UNAVAILABLE",
            "The search idempotency store is unavailable.",
            retry_after=retry_after_seconds,
        )
    return None


def error_response(
    status_code: int,
    code: str,
    message: str,
    *,
    retry_after: int | None = None,
) -> JSONResponse:
    headers = {"Retry-After": str(retry_after)} if retry_after is not None else None
    body = ProgressiveErrorResponse(
        error=ProgressiveErrorDetail(code=code, message=message)
    )
    return JSONResponse(
        status_code=status_code,
        content=body.model_dump(mode="json"),
        headers=headers,
    )
