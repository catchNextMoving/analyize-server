from datetime import datetime

from app.application.clarification import with_missing_chart_metadata_warning
from app.application.progressive.checkpoint import (
    SearchCheckpoint,
    effective_search_options,
)
from app.application.progressive.progressive_contract import (
    ProgressiveContractViolation,
)
from app.application.request import RequestResolutionFailure
from app.application.search_mapping import search_result
from app.chart_interpretation.metadata.models import ExtractedChartMetadata
from app.contracts.search import (
    AnalysisSearchRequest,
    AnalysisSearchResponse,
    ChartTarget,
    InputPattern,
    InputPatternResponse,
    ProgressiveSearchResult,
    QuerySummary,
    ResultSet,
    ResultTimeWindow,
    SearchContext,
    SearchResult,
    SearchResultsRequest,
    SearchResultsResponse,
    WarningMessage,
)
from app.query_preparation.models import PreparationFailure, PreparedQuery
from app.shared.enums import (
    MissingFieldCode,
    ResultSetStatus,
    SearchStatus,
    WarningCode,
)
from app.similarity_search.execution import SearchExecutionResult


class SearchResponseMapper:
    """Maps internal request/query/search outcomes to external response schemas."""

    def request_failure(
        self, failure: RequestResolutionFailure
    ) -> AnalysisSearchResponse:
        return AnalysisSearchResponse(
            status=failure.status,
            request_id=failure.request.request_id,
            search_profile=failure.request.search_options.search_profile,
            search_options=failure.request.search_options,
            warnings=failure.warnings,
            missing_fields=failure.missing_fields,
        )

    def missing_results_scope(
        self, request_id: str, missing_fields: list[MissingFieldCode]
    ) -> SearchResultsResponse:
        return SearchResultsResponse(
            status=SearchStatus.NEEDS_CLARIFICATION,
            request_id=request_id,
            missing_fields=missing_fields,
            warnings=with_missing_chart_metadata_warning(),
        )

    def integrated_response(
        self,
        *,
        request: AnalysisSearchRequest,
        prepared: PreparedQuery,
        metadata: ExtractedChartMetadata,
        execution: SearchExecutionResult,
        input_pattern: InputPattern,
        search_context: SearchContext,
        development_adapters: bool,
    ) -> AnalysisSearchResponse:
        results = [search_result(result) for result in execution.results]
        return AnalysisSearchResponse(
            status=execution.status,
            request_id=request.request_id,
            search_profile=request.search_options.search_profile,
            query_source=prepared.source,
            query=_query_summary(
                request=request,
                metadata=metadata,
                detected_candle_count=prepared.detected_candle_count,
                window_size=prepared.feature.window_size,
            ),
            search_options=effective_search_options(
                request, prepared.feature.window_size
            ),
            results=results,
            input_pattern=input_pattern,
            search_context=search_context,
            result_set=(
                None
                if execution.status == SearchStatus.FAILED
                else _result_set_from_results(results)
            ),
            warnings=[
                *prepared.warnings,
                *execution.warnings,
                *_backend_warnings(execution.status, development_adapters),
            ],
        )

    def preparation_failure(
        self,
        *,
        request: AnalysisSearchRequest,
        metadata: ExtractedChartMetadata,
        failure: PreparationFailure,
    ) -> AnalysisSearchResponse:
        query = (
            _query_summary(
                request=request,
                metadata=metadata,
                detected_candle_count=failure.detected_candle_count,
                window_size=failure.window_size,
            )
            if failure.detected_candle_count is not None
            and failure.window_size is not None
            else None
        )
        return AnalysisSearchResponse(
            status=failure.status,
            request_id=request.request_id,
            search_profile=request.search_options.search_profile,
            query_source=failure.query_source,
            query=query,
            search_options=request.search_options,
            missing_fields=list(failure.missing_fields),
            warnings=[
                *metadata.warnings,
                *[
                    warning
                    for warning in failure.warnings
                    if warning not in metadata.warnings
                ],
            ],
        )

    def input_pattern_failure(
        self,
        response: AnalysisSearchResponse,
    ) -> InputPatternResponse:
        return InputPatternResponse(
            status=response.status,
            request_id=response.request_id,
            input_pattern=response.input_pattern,
            search_context=response.search_context,
            warnings=response.warnings,
            missing_fields=response.missing_fields,
        )

    def input_pattern_success(
        self,
        *,
        request: AnalysisSearchRequest,
        prepared: PreparedQuery,
        checkpoint: SearchCheckpoint,
    ) -> InputPatternResponse:
        return InputPatternResponse(
            status=SearchStatus.OK,
            request_id=request.request_id,
            effective_search_options=checkpoint.effective_options,
            effective_search_options_hash=checkpoint.effective_options_hash,
            input_pattern=checkpoint.input_pattern,
            search_context=checkpoint.search_context,
            warnings=prepared.warnings,
        )

    def progressive_contract_failure(
        self,
        *,
        request_id: str,
        violation: ProgressiveContractViolation,
    ) -> SearchResultsResponse:
        return SearchResultsResponse(
            status=violation.status,
            request_id=request_id,
            warnings=[
                WarningMessage(
                    code=violation.warning_code,
                    message=violation.message,
                )
            ],
        )

    def progressive_results_response(
        self,
        *,
        request: SearchResultsRequest,
        execution: SearchExecutionResult,
        development_adapters: bool,
    ) -> SearchResultsResponse:
        results = [search_result(result) for result in execution.results]
        return SearchResultsResponse(
            status=(
                SearchStatus.OK
                if execution.status == SearchStatus.NOT_FOUND
                else execution.status
            ),
            request_id=request.request_id,
            result_set=(
                None
                if execution.status
                in {SearchStatus.FAILED, SearchStatus.INVALID_REQUEST}
                else _result_set_from_results(results)
            ),
            warnings=[
                *execution.warnings,
                *_backend_warnings(execution.status, development_adapters),
            ],
        )


def _result_set_from_results(results: list[SearchResult]) -> ResultSet:
    return ResultSet(
        status=ResultSetStatus.SUCCEEDED if results else ResultSetStatus.NOT_FOUND,
        result_count=len(results),
        chart_preview_limit=4,
        results=[_progressive_result(result) for result in results],
    )


def _progressive_result(result: SearchResult) -> ProgressiveSearchResult:
    start_time = _epoch_seconds(result.start_time)
    end_time = _epoch_seconds(result.end_time)
    candidate_listing = result.candidate_listing
    chart_target = ChartTarget(
        listing_id=candidate_listing.listing_id,
        timeframe=result.interval.value,
        start_time=start_time,
        end_time=end_time,
        highlight_start_time=start_time,
        highlight_end_time=end_time,
    )
    return ProgressiveSearchResult(
        rank=result.rank,
        similarity_score=result.score,
        candidate_listing=candidate_listing,
        chart_target=chart_target,
        window=ResultTimeWindow(start_time=start_time, end_time=end_time),
    )


def _epoch_seconds(value: datetime) -> int:
    return int(value.timestamp())


def _query_summary(
    *,
    request: AnalysisSearchRequest,
    metadata: ExtractedChartMetadata,
    detected_candle_count: int,
    window_size: int,
) -> QuerySummary:
    assert request.search_options.search_profile is not None
    return QuerySummary(
        symbol=metadata.symbol,
        interval=metadata.interval,
        range_start=metadata.date_range.start_time if metadata.date_range else None,
        range_end=metadata.date_range.end_time if metadata.date_range else None,
        detected_candle_count=detected_candle_count,
        search_profile=request.search_options.search_profile,
        window_size=window_size,
        distance_metric=request.search_options.distance_metric,
    )


def _backend_warnings(
    status: SearchStatus, development_adapters: bool
) -> list[WarningMessage]:
    if status != SearchStatus.OK or not development_adapters:
        return []
    return [
        WarningMessage(
            code=WarningCode.DEVELOPMENT_ADAPTER,
            message="using in-memory development adapters instead of production DB/pgvector",
        )
    ]
