import re
from dataclasses import dataclass
from functools import partial
from urllib.parse import unquote_to_bytes

from fastapi import APIRouter, HTTPException, Request
from pydantic import ValidationError
from starlette.datastructures import FormData, UploadFile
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
from app.services.analysis_service import AnalysisService, create_analysis_service
from app.services.progressive_search import ProgressiveSearchExecutor, validate_results_contract

router = APIRouter(prefix="/analysis", tags=["analysis"])
searches_router = APIRouter(tags=["analysis"])

_MULTIPART_OVERHEAD_BYTES = 1024 * 1024


@router.post("/search", response_model=AnalysisSearchResponse)
async def search_analysis(
    request: AnalysisSearchRequest,
    http_request: Request,
) -> AnalysisSearchResponse:
    service = _create_analysis_service(http_request)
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
    service = _create_analysis_service(http_request)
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
    service = _create_analysis_service(http_request)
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
    service = _create_analysis_service(http_request)
    executor = ProgressiveSearchExecutor(http_request.app.state.search_idempotency_store)
    try:
        response_json = await _search_task_runner(http_request).run(
            executor.execute,
            idempotency_key=idempotency_key,
            stage="results",
            payload_hash=payload_hash,
            image_hash=None,
            operation=partial(service.search_results, request),
            include_v2_fields=settings.progressive_response_v2_enabled,
            trace_id=request.request_id,
        )
    except Exception as exc:
        error_response = progressive_exception_response(exc, settings.search_idempotency_retry_after_seconds)
        if error_response is None:
            raise
        return error_response
    return Response(content=response_json, media_type="application/json")


def _create_analysis_service(request: Request) -> AnalysisService:
    openai_client = request.app.state.openai_client
    if openai_client is None:
        return create_analysis_service()
    return create_analysis_service(openai_client=openai_client)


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

    body = await http_request.body()
    if len(body) > max_body_bytes:
        raise _image_http_exception(
            ImageInputViolation(
                code="MULTIPART_BODY_TOO_LARGE",
                message=f"multipart request must not exceed {max_body_bytes} bytes",
            )
        )
    form = await _read_form(http_request)
    raw_parts = _parse_multipart_parts(body, http_request.headers.get("content-type", ""))

    request_part = form.get("request") or _find_request_raw_part(raw_parts)
    if request_part is None:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "missing_request_part",
                "message": "missing request multipart part",
                "parts": _part_debug_summary(form, raw_parts),
            },
        )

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

    image = form.get("image") or _find_image_raw_part(raw_parts)
    if image is not None and not isinstance(image, (UploadFile, RawMultipartPart)):
        raise HTTPException(status_code=400, detail="image multipart part must be a file")
    image_bytes = await _read_image_bytes(image)
    if image_bytes is not None:
        try:
            validate_image_input(
                image_bytes,
                max_bytes=settings.search_max_image_bytes,
                max_pixels=settings.search_max_image_pixels,
                max_dimension=settings.search_max_image_dimension,
            )
        except ImageInputViolation as exc:
            raise _image_http_exception(exc) from exc
    image_filename = image.filename if image is not None else None
    return parsed_request, image_bytes, image_filename


def _content_length(request: Request) -> int | None:
    value = request.headers.get("content-length")
    if value is None:
        return None
    try:
        parsed = int(value)
    except ValueError:
        return None
    return parsed if parsed >= 0 else None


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


@dataclass(frozen=True)
class RawMultipartPart:
    name: str | None
    filename: str | None
    content_type: str | None
    body: bytes


async def _read_form(request: Request) -> FormData:
    try:
        return await request.form()
    except Exception:
        return FormData()


async def _read_request_json_part(request_part: str | UploadFile | RawMultipartPart) -> str:
    if isinstance(request_part, str):
        return request_part

    if isinstance(request_part, UploadFile):
        try:
            return (await request_part.read()).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise HTTPException(status_code=400, detail="request multipart part must be utf-8 JSON") from exc

    if isinstance(request_part, RawMultipartPart):
        try:
            return request_part.body.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise HTTPException(status_code=400, detail="request multipart part must be utf-8 JSON") from exc

    raise HTTPException(status_code=400, detail="request multipart part must be JSON")


async def _read_image_bytes(image: UploadFile | RawMultipartPart | None) -> bytes | None:
    if image is None:
        return None
    if isinstance(image, UploadFile):
        return await image.read()
    return image.body


def _parse_multipart_parts(body: bytes, content_type: str) -> list[RawMultipartPart]:
    boundary = _multipart_boundary(content_type)
    if not boundary:
        return []

    delimiter = b"--" + boundary
    parts: list[RawMultipartPart] = []
    for segment in body.split(delimiter):
        segment = segment.strip(b"\r\n")
        if not segment or segment == b"--" or segment.startswith(b"--"):
            continue

        header_blob, separator, part_body = segment.partition(b"\r\n\r\n")
        if not separator:
            header_blob, separator, part_body = segment.partition(b"\n\n")
        if not separator:
            continue
        if part_body.endswith(b"\r\n"):
            part_body = part_body[:-2]
        elif part_body.endswith(b"\n"):
            part_body = part_body[:-1]

        headers = _parse_part_headers(header_blob)
        content_disposition = headers.get("content-disposition", "")
        parts.append(
            RawMultipartPart(
                name=_content_disposition_param(content_disposition, "name"),
                filename=_content_disposition_param(content_disposition, "filename"),
                content_type=headers.get("content-type"),
                body=part_body,
            )
        )
    return parts


def _multipart_boundary(content_type: str) -> bytes | None:
    match = re.search(r'boundary=(?:"([^"]+)"|([^;]+))', content_type, flags=re.IGNORECASE)
    if not match:
        return None
    return (match.group(1) or match.group(2)).strip().encode("latin-1")


def _parse_part_headers(header_blob: bytes) -> dict[str, str]:
    headers: dict[str, str] = {}
    for line in header_blob.decode("latin-1", errors="replace").splitlines():
        name, separator, value = line.partition(":")
        if separator:
            headers[name.strip().lower()] = value.strip()
    return headers


def _content_disposition_param(content_disposition: str, param_name: str) -> str | None:
    extended_match = re.search(
        rf'(?:^|;)\s*{re.escape(param_name)}\*=(?:"([^"]*)"|([^;]*))',
        content_disposition,
        flags=re.IGNORECASE,
    )
    if extended_match:
        return _decode_extended_param((extended_match.group(1) or extended_match.group(2)).strip())

    match = re.search(
        rf'(?:^|;)\s*{re.escape(param_name)}=(?:"([^"]*)"|([^;]*))',
        content_disposition,
        flags=re.IGNORECASE,
    )
    if not match:
        return None
    value = (match.group(1) or match.group(2)).strip()
    return value or None


def _decode_extended_param(value: str) -> str | None:
    if not value:
        return None
    _, _, encoded = value.rpartition("''")
    raw_value = encoded or value
    try:
        return unquote_to_bytes(raw_value).decode("utf-8")
    except UnicodeDecodeError:
        return raw_value


def _find_request_raw_part(parts: list[RawMultipartPart]) -> RawMultipartPart | None:
    for part in parts:
        if part.name == "request":
            return part
    for part in parts:
        if (part.content_type or "").split(";")[0].strip().lower() == "application/json":
            return part
    return None


def _find_image_raw_part(parts: list[RawMultipartPart]) -> RawMultipartPart | None:
    for part in parts:
        if part.name == "image":
            return part
    for part in parts:
        if (part.content_type or "").strip().lower().startswith("image/"):
            return part
    return None


def _part_debug_summary(form: FormData, raw_parts: list[RawMultipartPart]) -> dict[str, list[dict[str, str | None]]]:
    form_parts = [
        {
            "name": key,
            "filename": value.filename if isinstance(value, UploadFile) else None,
            "content_type": value.content_type if isinstance(value, UploadFile) else None,
            "kind": "file" if isinstance(value, UploadFile) else "field",
        }
        for key, value in form.multi_items()
    ]
    raw_part_summary = [
        {
            "name": part.name,
            "filename": part.filename,
            "content_type": part.content_type,
            "kind": "file" if part.filename else "field",
        }
        for part in raw_parts
    ]
    return {"form": form_parts, "raw": raw_part_summary}
