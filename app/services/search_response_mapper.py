from datetime import datetime

from app.core.canonical import canonical_json_hash
from app.domain.enums import (
    ExtractionMethod,
    ProductForm,
    QuerySourceType,
    ResultSetStatus,
    SearchStatus,
)
from app.domain.listings import product_form_for_instrument_type
from app.domain.models import CONTEXT_SCHEMA_VERSION
from app.features.chart_metadata import ExtractedChartMetadata
from app.schemas.analysis import (
    AnalysisSearchRequest,
    AnalysisSearchResponse,
    ChartTarget,
    EffectiveSearchOptionRequest,
    InputPattern,
    InputPatternResponse,
    PatternPoint,
    ProgressiveSearchResult,
    QuerySummary,
    ResultSet,
    ResultTimeWindow,
    SearchContext,
    SearchResultsRequest,
    SearchResultsResponse,
    SourceChart,
    WarningMessage,
)
from app.services.market_symbol_resolver import ResolvedMarketSymbol
from app.services.progressive_contract import ProgressiveContractViolation
from app.services.query_preparation_models import PreparationFailure, PreparedQuery
from app.services.search_execution import SearchExecutionResult
from app.services.search_options import (
    normalize_asset_class,
    query_asset_class,
    query_product_form,
)
from app.services.search_request_resolver import query_market_type_hint


def _effective_search_options(
    request: AnalysisSearchRequest,
    window_size: int,
) -> EffectiveSearchOptionRequest:
    return EffectiveSearchOptionRequest.model_validate(
        {
            **request.search_options.model_dump(mode="python"),
            "window_size": window_size,
        }
    )


class SearchResponseMapper:
    """Maps internal request/query/search outcomes to external response schemas."""

    def integrated_response(
        self,
        *,
        request: AnalysisSearchRequest,
        prepared: PreparedQuery,
        metadata: ExtractedChartMetadata,
        execution: SearchExecutionResult,
        input_pattern: InputPattern,
        search_context: SearchContext,
        backend_warnings: list[WarningMessage],
    ) -> AnalysisSearchResponse:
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
            search_options=_effective_search_options(
                request, prepared.feature.window_size
            ),
            results=execution.results,
            input_pattern=input_pattern,
            search_context=search_context,
            result_set=(
                None
                if execution.status == SearchStatus.FAILED
                else _result_set_from_results(execution.results)
            ),
            warnings=[
                *prepared.warnings,
                *execution.warnings,
                *backend_warnings,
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
        metadata: ExtractedChartMetadata,
        market_symbol: ResolvedMarketSymbol | None,
    ) -> InputPatternResponse:
        input_pattern, search_context = self.progressive_payload(
            prepared=prepared,
            request=request,
            metadata=metadata,
            market_symbol=market_symbol,
        )
        effective_options = _effective_search_options(
            request, prepared.feature.window_size
        )
        effective_options_hash = canonical_json_hash(
            effective_options.model_dump(mode="json", by_alias=True)
        )
        search_context = search_context.model_copy(
            update={
                "context_schema_version": CONTEXT_SCHEMA_VERSION,
                "effective_search_options_hash": effective_options_hash,
            }
        )
        return InputPatternResponse(
            status=SearchStatus.OK,
            request_id=request.request_id,
            effective_search_options=effective_options,
            effective_search_options_hash=effective_options_hash,
            input_pattern=input_pattern,
            search_context=search_context,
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
        backend_warnings: list[WarningMessage],
    ) -> SearchResultsResponse:
        return SearchResultsResponse(
            status=(
                SearchStatus.OK
                if execution.status == SearchStatus.NOT_FOUND
                else execution.status
            ),
            request_id=request.request_id,
            result_set=(
                None
                if execution.status == SearchStatus.FAILED
                else _result_set_from_results(execution.results)
            ),
            warnings=[*execution.warnings, *backend_warnings],
        )

    def progressive_payload(
        self,
        *,
        prepared: PreparedQuery,
        request: AnalysisSearchRequest,
        metadata: ExtractedChartMetadata,
        market_symbol: ResolvedMarketSymbol | None,
    ) -> tuple[InputPattern, SearchContext]:
        return (
            _input_pattern_from_prepared(
                prepared,
                request,
                metadata,
                market_symbol,
            ),
            _search_context_from_prepared(
                prepared,
                request,
                metadata,
                market_symbol,
            ),
        )


def _input_pattern_from_prepared(
    prepared: PreparedQuery,
    request: AnalysisSearchRequest,
    metadata: ExtractedChartMetadata,
    market_symbol: ResolvedMarketSymbol | None,
) -> InputPattern:
    source_chart = _source_chart(metadata, market_symbol)
    legacy_identity = None
    if (
        market_symbol is not None
        and market_symbol.asset_class == "crypto"
        and metadata.symbol
    ):
        legacy_identity = _market_identity(
            market_type=_query_market_type(request, market_symbol),
            exchange=metadata.exchange,
            market_symbol=market_symbol,
        )
    price_levels = prepared.display_price_levels

    points = [
        PatternPoint(x=index, y=round(float(value), 6))
        for index, value in enumerate(price_levels)
    ]
    return InputPattern(
        asset_class=(
            legacy_identity["asset_class"]
            if legacy_identity
            else source_chart.asset_class
        ),
        market=(
            legacy_identity["market"]
            if legacy_identity
            else (source_chart.exchange or "unknown")
        ),
        symbol=source_chart.symbol,
        exchange=(
            legacy_identity["exchange"] if legacy_identity else source_chart.exchange
        ),
        timeframe=source_chart.interval.value if source_chart.interval else None,
        instrument_type=(
            legacy_identity["instrument_type"]
            if legacy_identity
            else source_chart.instrument_type
        ),
        product_form=source_chart.product_form,
        data_provider=(
            legacy_identity["data_provider"]
            if legacy_identity
            else (source_chart.exchange.lower() if source_chart.exchange else None)
        ),
        point_count=len(points),
        extraction_confidence=prepared.extraction_confidence,
        extraction_method=_extraction_method(prepared.source),
        source_chart=source_chart,
        points=points,
    )


def _search_context_from_prepared(
    prepared: PreparedQuery,
    request: AnalysisSearchRequest,
    metadata: ExtractedChartMetadata,
    market_symbol: ResolvedMarketSymbol | None,
) -> SearchContext:
    assert request.search_options.search_profile is not None
    return SearchContext(
        request_id=request.request_id,
        symbol=metadata.symbol,
        timeframe=metadata.interval.value if metadata.interval else None,
        market_type=_query_market_type(request, market_symbol),
        asset_class=query_asset_class(metadata),
        instrument_type=metadata.instrument_type,
        product_form=query_product_form(metadata),
        range_start=metadata.date_range.start_time if metadata.date_range else None,
        range_end=metadata.date_range.end_time if metadata.date_range else None,
        query_source=prepared.source,
        search_profile=request.search_options.search_profile,
        window_size=prepared.feature.window_size,
        distance_metric=request.search_options.distance_metric,
        feature_version=prepared.feature.feature_version,
        feature_vector=[float(value) for value in prepared.feature.vector],
        source_chart=_source_chart(metadata, market_symbol),
    )


def _extraction_method(source: QuerySourceType) -> ExtractionMethod:
    if source == QuerySourceType.DB_OHLCV:
        return ExtractionMethod.DATABASE
    if source == QuerySourceType.DB_OHLCV_WITH_IMAGE_TAIL:
        return ExtractionMethod.DATABASE_WITH_IMAGE_TAIL
    return ExtractionMethod.IMAGE_FALLBACK


def _result_set_from_results(results) -> ResultSet:
    return ResultSet(
        status=ResultSetStatus.SUCCEEDED if results else ResultSetStatus.NOT_FOUND,
        result_count=len(results),
        chart_preview_limit=4,
        results=[_progressive_result(result) for result in results],
    )


def _progressive_result(result) -> ProgressiveSearchResult:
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


def _query_market_type(
    request: AnalysisSearchRequest,
    market_symbol: ResolvedMarketSymbol | None = None,
) -> str | None:
    if market_symbol is None or market_symbol.asset_class != "crypto":
        return None
    return query_market_type_hint(request) or market_symbol.market_type


def _source_chart(
    metadata: ExtractedChartMetadata,
    market_symbol: ResolvedMarketSymbol | None,
) -> SourceChart:
    asset_class = (
        normalize_asset_class(
            metadata.asset_class
            or (market_symbol.asset_class if market_symbol else None)
        )
        or "unknown"
    )
    exchange = metadata.exchange or (market_symbol.exchange if market_symbol else None)
    instrument_type = metadata.instrument_type or (
        market_symbol.instrument_type if market_symbol else None
    )
    product_form = metadata.product_form
    if product_form is None:
        inferred_product_form = product_form_for_instrument_type(instrument_type)
        product_form = (
            None
            if inferred_product_form == ProductForm.UNKNOWN
            else inferred_product_form
        )
    return SourceChart(
        source_type="image",
        asset_class=asset_class.lower(),
        instrument_name=metadata.instrument_name,
        symbol=metadata.symbol,
        exchange=exchange,
        interval=metadata.interval,
        date_range=metadata.date_range,
        instrument_type=instrument_type,
        product_form=product_form,
        chart_type=metadata.chart_type,
        confidence=metadata.confidence,
        visible_time_ticks=list(metadata.visible_time_ticks),
        date_range_is_inferred=metadata.date_range_is_inferred,
    )


def _market_identity(
    market_type: str | None,
    exchange: str | None,
    market_symbol: ResolvedMarketSymbol,
) -> dict[str, str]:
    normalized_market_type = (market_type or market_symbol.market_type or "").upper()
    resolved_exchange = market_symbol.exchange or exchange
    if not normalized_market_type or not resolved_exchange:
        raise ValueError("resolved source listing requires exchange and market type")
    return {
        "asset_class": market_symbol.asset_class,
        "market": (
            f"{resolved_exchange.upper()}_"
            f"{_market_type_slug(normalized_market_type).upper()}"
        ),
        "exchange": resolved_exchange.upper(),
        "instrument_type": market_symbol.instrument_type,
        "data_provider": (market_symbol.data_provider or resolved_exchange).lower(),
    }


def _market_type_slug(market_type: str) -> str:
    return {
        "USD_M_FUTURES": "usdt_futures",
        "COIN_M_FUTURES": "coin_futures",
        "SPOT": "spot",
    }.get(market_type.upper(), market_type.lower())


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
