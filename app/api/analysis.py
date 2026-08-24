from collections.abc import AsyncIterator
from functools import partial

from fastapi import APIRouter, HTTPException, Request
from pydantic import ValidationError
from starlette.datastructures import FormData, UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.responses import Response

from app.api.progressive import (
    PROGRESSIVE_ERROR_RESPONSES,
    progressive_exception_response,
    resolve_idempotency_key,
)
from app.core.canonical import canonical_payload_hash
from app.core.concurrency import SearchTaskRunner
from app.features.image_input import ImageInputViolation, validate_image_input
from app.schemas.analysis import (
    AnalysisSearchRequest,
    AnalysisSearchResponse,
    InputPatternResponse,
    SearchResultsRequest,
    SearchResultsResponse,
)
from app.services.analysis_service import AnalysisService
from app.services.progressive_search import ProgressiveSearchExecutor, validate_results_contract

router = APIRouter(prefix="/analysis", tags=["analysis"])
searches_router = APIRouter(tags=["analysis"])

_MULTIPART_OVERHEAD_BYTES = 1024 * 1024
_REQUEST_JSON_MAX_BYTES = 256 * 1024
_UPLOAD_READ_CHUNK_BYTES = 64 * 1024


@router.post("/search", response_model=AnalysisSearchResponse)
async def search_analysis(
    request: AnalysisSearchRequest,
    http_request: Request,
) -> AnalysisSearchResponse:
    service = _analysis_service(http_request)
    return await _search_task_runner(http_request).run(
        service.search,
        request,
        trace_id=request.request_id,
    )


@searches_router.post("/searches", response_model=AnalysisSearchResponse)
async def create_search(
    http_request: Request,
) -> AnalysisSearchResponse:
    parsed_request, image_bytes, image_filename = await _read_multipart_search_request(http_request)
    service = _analysis_service(http_request)
    return await _search_task_runner(http_request).run(
        service.search,
        parsed_request,
        image_bytes=image_bytes,
        image_filename=image_filename,
        trace_id=parsed_request.request_id,
    )


@searches_router.post(
    "/searches/input-pattern",
    response_model=InputPatternResponse,
    responses=PROGRESSIVE_ERROR_RESPONSES,
)
async def create_input_pattern(
    http_request: Request,
) -> Response:
    parsed_request, image_bytes, image_filename = await _read_multipart_search_request(http_request)
    settings = http_request.app.state.settings
    idempotency_key, key_error = resolve_idempotency_key(
        http_request,
        parsed_request.request_id,
        "input-pattern",
    )
    if key_error is not None:
        return key_error

    payload_hash, image_hash = canonical_payload_hash(
        parsed_request.model_dump(mode="json", by_alias=True),
        image_bytes=image_bytes,
    )
    service = _analysis_service(http_request)
    executor = ProgressiveSearchExecutor(http_request.app.state.search_idempotency_store)
    try:
        response_json = await _search_task_runner(http_request).run(
            executor.execute,
            idempotency_key=idempotency_key,
            stage="input-pattern",
            payload_hash=payload_hash,
            image_hash=image_hash,
            operation=partial(
                service.extract_input_pattern,
                parsed_request,
                image_bytes=image_bytes,
                image_filename=image_filename,
            ),
            response_model=InputPatternResponse,
            include_v2_fields=settings.progressive_response_v2_enabled,
            trace_id=parsed_request.request_id,
        )
    except Exception as exc:
        error_response = progressive_exception_response(exc, settings.search_idempotency_retry_after_seconds)
        if error_response is None:
            raise
        return error_response
    return Response(content=response_json, media_type="application/json")


@searches_router.post(
    "/searches/results",
    response_model=SearchResultsResponse,
    responses=PROGRESSIVE_ERROR_RESPONSES,
)
async def create_search_results(
    request: SearchResultsRequest,
    http_request: Request,
) -> Response:
    settings = http_request.app.state.settings
    try:
        validate_results_contract(request, settings.progressive_response_v2_enabled)
    except Exception as exc:
        error_response = progressive_exception_response(exc, settings.search_idempotency_retry_after_seconds)
        if error_response is None:
            raise
        return error_response

    idempotency_key, key_error = resolve_idempotency_key(http_request, request.request_id, "results")
    if key_error is not None:
        return key_error

    payload_hash, _ = canonical_payload_hash(request.model_dump(mode="json", by_alias=True))
    service = _analysis_service(http_request)
    executor = ProgressiveSearchExecutor(http_request.app.state.search_idempotency_store)
    try:
        response_json = await _search_task_runner(http_request).run(
            executor.execute,
            idempotency_key=idempotency_key,
            stage="results",
            payload_hash=payload_hash,
            image_hash=None,
            operation=partial(service.search_results, request),
            response_model=SearchResultsResponse,
            include_v2_fields=settings.progressive_response_v2_enabled,
            trace_id=request.request_id,
        )
    except Exception as exc:
        error_response = progressive_exception_response(exc, settings.search_idempotency_retry_after_seconds)
        if error_response is None:
            raise
        return error_response
    return Response(content=response_json, media_type="application/json")


def _analysis_service(request: Request) -> AnalysisService:
    return request.app.state.analysis_service


def _search_task_runner(request: Request) -> SearchTaskRunner:
    return request.app.state.search_task_runner


async def _read_multipart_search_request(
    http_request: Request,
) -> tuple[AnalysisSearchRequest, bytes | None, str | None]:
    settings = http_request.app.state.settings
    max_body_bytes = settings.search_max_image_bytes + _MULTIPART_OVERHEAD_BYTES
    content_length = _content_length(http_request)
    if content_length is not None and content_length > max_body_bytes:
        raise _image_http_exception(
            ImageInputViolation(
                code="MULTIPART_BODY_TOO_LARGE",
                message=f"multipart request must not exceed {max_body_bytes} bytes",
            )
        )

    form = await _parse_multipart_form(
        http_request,
        max_body_bytes=max_body_bytes,
    )
    try:
        _reject_unknown_multipart_parts(form)
        request_part = _single_multipart_part(form, "request", required=True)
        request_json = await _read_request_json_part(request_part)
        try:
            parsed_request = AnalysisSearchRequest.model_validate_json(request_json)
        except ValidationError as exc:
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "invalid_request_json",
                    "message": "request multipart part must be valid AnalysisSearchRequest JSON",
                    "errors": exc.errors(include_input=False),
                },
            ) from exc

        image = _single_multipart_part(form, "image", required=False)
        if image is not None and not isinstance(image, UploadFile):
            raise _multipart_http_exception(
                "invalid_image_part",
                "image multipart part must be a file",
            )
        image_bytes = await _read_upload_bytes(
            image,
            max_bytes=settings.search_max_image_bytes,
        )
        if image_bytes is not None:
            try:
                validate_image_input(
                    image_bytes,
                    max_bytes=settings.search_max_image_bytes,
                    max_pixels=settings.search_max_image_pixels,
                    max_dimension=settings.search_max_image_dimension,
                    content_type=image.content_type if image is not None else None,
                )
            except ImageInputViolation as exc:
                raise _image_http_exception(exc) from exc
        image_filename = image.filename if image is not None else None
        return parsed_request, image_bytes, image_filename
    finally:
        await form.close()


def _content_length(request: Request) -> int | None:
    value = request.headers.get("content-length")
    if value is None:
        return None
    try:
        parsed = int(value)
    except ValueError as exc:
        raise _multipart_http_exception(
            "invalid_content_length",
            "Content-Length must be a non-negative integer",
        ) from exc
    if parsed < 0:
        raise _multipart_http_exception(
            "invalid_content_length",
            "Content-Length must be a non-negative integer",
        )
    return parsed


def _image_http_exception(exc: ImageInputViolation) -> HTTPException:
    status_code = 413 if exc.code in {
        "MULTIPART_BODY_TOO_LARGE",
        "IMAGE_TOO_LARGE",
        "IMAGE_DIMENSIONS_TOO_LARGE",
    } else 400
    return HTTPException(
        status_code=status_code,
        detail={"code": exc.code, "message": exc.message},
    )


class _MultipartBodyTooLarge(MultiPartException):
    pass


async def _parse_multipart_form(
    request: Request,
    *,
    max_body_bytes: int,
) -> FormData:
    content_type = request.headers.get("content-type", "")
    if not content_type.lower().startswith("multipart/form-data"):
        raise HTTPException(
            status_code=415,
            detail={
                "code": "unsupported_media_type",
                "message": "Content-Type must be multipart/form-data",
            },
        )

    parser = MultiPartParser(
        request.headers,
        _bounded_request_stream(request, max_body_bytes=max_body_bytes),
        max_files=4,
        max_fields=4,
        max_part_size=_REQUEST_JSON_MAX_BYTES,
    )
    try:
        return await parser.parse()
    except _MultipartBodyTooLarge as exc:
        raise _image_http_exception(
            ImageInputViolation(
                code="MULTIPART_BODY_TOO_LARGE",
                message=f"multipart request must not exceed {max_body_bytes} bytes",
            )
        ) from exc
    except MultiPartException as exc:
        raise _multipart_http_exception(
            "malformed_multipart",
            f"malformed multipart request: {exc.message}",
        ) from exc


async def _bounded_request_stream(
    request: Request,
    *,
    max_body_bytes: int,
) -> AsyncIterator[bytes]:
    total_bytes = 0
    async for chunk in request.stream():
        total_bytes += len(chunk)
        if total_bytes > max_body_bytes:
            raise _MultipartBodyTooLarge(
                f"multipart request must not exceed {max_body_bytes} bytes"
            )
        yield chunk


def _reject_unknown_multipart_parts(form: FormData) -> None:
    unknown_names = sorted(
        str(name) for name in set(form.keys()) - {"request", "image"}
    )
    if unknown_names:
        raise _multipart_http_exception(
            "unknown_multipart_part",
            f"unsupported multipart part: {unknown_names[0]}",
        )


def _single_multipart_part(
    form: FormData,
    name: str,
    *,
    required: bool,
) -> str | UploadFile | None:
    values = form.getlist(name)
    if not values:
        if required:
            raise _multipart_http_exception(
                f"missing_{name}_part",
                f"missing {name} multipart part",
            )
        return None
    if len(values) > 1:
        raise _multipart_http_exception(
            f"duplicate_{name}_part",
            f"multipart request must contain only one {name} part",
        )
    value = values[0]
    if not isinstance(value, (str, UploadFile)):
        raise _multipart_http_exception(
            f"invalid_{name}_part",
            f"invalid {name} multipart part",
        )
    return value


async def _read_request_json_part(request_part: str | UploadFile) -> str:
    if isinstance(request_part, str):
        if len(request_part.encode("utf-8")) > _REQUEST_JSON_MAX_BYTES:
            raise _multipart_http_exception(
                "request_part_too_large",
                f"request multipart part must not exceed {_REQUEST_JSON_MAX_BYTES} bytes",
                status_code=413,
            )
        return request_part

    if isinstance(request_part, UploadFile):
        content_type = (request_part.content_type or "").split(";", 1)[0].strip().lower()
        if content_type not in {"application/json", "application/octet-stream"}:
            raise _multipart_http_exception(
                "invalid_request_content_type",
                "request file part Content-Type must be application/json",
            )
        try:
            request_bytes = await _read_upload_bytes(
                request_part,
                max_bytes=_REQUEST_JSON_MAX_BYTES,
                too_large_code="request_part_too_large",
            )
            assert request_bytes is not None
            return request_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise _multipart_http_exception(
                "invalid_request_encoding",
                "request multipart part must be UTF-8 JSON",
            ) from exc

    raise _multipart_http_exception(
        "invalid_request_part",
        "request multipart part must be JSON",
    )


async def _read_upload_bytes(
    upload: UploadFile | None,
    *,
    max_bytes: int,
    too_large_code: str = "IMAGE_TOO_LARGE",
) -> bytes | None:
    if upload is None:
        return None
    chunks: list[bytes] = []
    total_bytes = 0
    while True:
        chunk = await upload.read(_UPLOAD_READ_CHUNK_BYTES)
        if not chunk:
            break
        total_bytes += len(chunk)
        if total_bytes > max_bytes:
            raise _multipart_http_exception(
                too_large_code,
                f"multipart file part must not exceed {max_bytes} bytes",
                status_code=413,
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _multipart_http_exception(
    code: str,
    message: str,
    *,
    status_code: int = 400,
) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={"code": code, "message": message},
    )
