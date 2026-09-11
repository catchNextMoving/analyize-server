from functools import partial

from fastapi import APIRouter, Request
from starlette.responses import Response

from app.api.multipart_search import read_multipart_search_request
from app.api.progressive import (
    PROGRESSIVE_ERROR_RESPONSES,
    progressive_exception_response,
    resolve_idempotency_key,
)
from app.application.analysis_service import AnalysisService
from app.application.progressive.progressive_contract import (
    ProgressiveContractValidator,
)
from app.application.progressive.progressive_search import (
    ProgressiveSearchContractError,
    ProgressiveSearchExecutor,
)
from app.contracts.search import (
    AnalysisSearchRequest,
    AnalysisSearchResponse,
    InputPatternResponse,
    SearchResultsRequest,
    SearchResultsResponse,
)
from app.core.canonical import canonical_payload_hash
from app.core.concurrency import SearchTaskRunner

router = APIRouter(prefix="/analysis", tags=["analysis"])
searches_router = APIRouter(tags=["analysis"])


@router.post("/search", response_model=AnalysisSearchResponse)
async def search_analysis(
    request: AnalysisSearchRequest,
    http_request: Request,
) -> AnalysisSearchResponse:
    http_request.state.monitoring_request_id = request.request_id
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
    parsed_request, image_bytes, image_filename = await read_multipart_search_request(
        http_request
    )
    http_request.state.monitoring_request_id = parsed_request.request_id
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
    parsed_request, image_bytes, image_filename = await read_multipart_search_request(
        http_request
    )
    http_request.state.monitoring_request_id = parsed_request.request_id
    settings = http_request.app.state.settings
    idempotency_key, key_error = resolve_idempotency_key(
        http_request,
        parsed_request.request_id,
        "input-pattern",
    )
    if key_error is not None:
        return key_error

    assert idempotency_key is not None
    payload_hash, image_hash = canonical_payload_hash(
        parsed_request.model_dump(mode="json", by_alias=True),
        image_bytes=image_bytes,
    )
    service = _analysis_service(http_request)
    executor = ProgressiveSearchExecutor(
        http_request.app.state.search_idempotency_store
    )
    try:
        response_json = await _search_task_runner(http_request).run(
            executor.execute,
            request_id=parsed_request.request_id,
            account_tier=parsed_request.account_tier,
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
            trace_id=parsed_request.request_id,
        )
    except Exception as exc:
        error_response = progressive_exception_response(
            exc, settings.search_idempotency_retry_after_seconds
        )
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
    http_request.state.monitoring_request_id = request.request_id
    settings = http_request.app.state.settings
    contract_validation = ProgressiveContractValidator().validate(request)
    contract_conflict = contract_validation.http_conflict
    if contract_conflict is not None:
        error_response = progressive_exception_response(
            ProgressiveSearchContractError(
                contract_conflict.code,
                contract_conflict.message,
            ),
            settings.search_idempotency_retry_after_seconds,
        )
        assert error_response is not None
        return error_response

    idempotency_key, key_error = resolve_idempotency_key(
        http_request, request.request_id, "results"
    )
    if key_error is not None:
        return key_error

    assert idempotency_key is not None
    payload_hash, _ = canonical_payload_hash(
        request.model_dump(mode="json", by_alias=True)
    )
    service = _analysis_service(http_request)
    executor = ProgressiveSearchExecutor(
        http_request.app.state.search_idempotency_store
    )
    try:
        response_json = await _search_task_runner(http_request).run(
            executor.execute,
            request_id=request.request_id,
            account_tier=request.account_tier,
            idempotency_key=idempotency_key,
            stage="results",
            payload_hash=payload_hash,
            image_hash=None,
            operation=partial(
                service.search_results,
                request,
            ),
            response_model=SearchResultsResponse,
            trace_id=request.request_id,
        )
    except Exception as exc:
        error_response = progressive_exception_response(
            exc, settings.search_idempotency_retry_after_seconds
        )
        if error_response is None:
            raise
        return error_response
    return Response(content=response_json, media_type="application/json")


def _analysis_service(request: Request) -> AnalysisService:
    return request.app.state.analysis_service


def _search_task_runner(request: Request) -> SearchTaskRunner:
    return request.app.state.search_task_runner
