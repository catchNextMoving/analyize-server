from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from math import ceil

from app.core.config import Settings, get_settings
from app.core.canonical import canonical_json_hash
from app.clients.openai_client import OpenAIClient
from app.clients.openai_metadata import OpenAIChartMetadataExtractor
from app.clients.openai_search_intent import OpenAISearchIntentResolver
from app.external_io import RepositoryError
from app.domain.enums import (
    AssetScope,
    CandleInterval,
    DistanceMetric,
    ExtractionMethod,
    InstrumentTypeScope,
    MINUTE_CANDLE_INTERVALS,
    ProductForm,
    ProductFormScope,
    QuerySourceType,
    ResultSetStatus,
    SearchProfile,
    SearchStatus,
    SymbolMode,
    TimeframeMode,
    WarningCode,
)
from app.domain.intervals import interval_duration as _interval_duration
from app.domain.listings import listing_id_for_market, product_form_for_instrument_type
from app.domain.models import (
    CANDIDATE_POOL_MULTIPLIER,
    CONTEXT_SCHEMA_VERSION,
    FEATURE_VERSION,
    PER_CANDLE_FEATURE_COUNT,
    SUPPORTED_WINDOW_SIZES,
    Candle,
    SearchOptions,
    WindowFeature,
)
from app.features.chart_metadata import ChartMetadataExtractor, ExtractedChartMetadata
from app.features.chart_shape import ImageCandleExtractor, ImageShapeExtractor
from app.features.shape_quality import (
    IMAGE_FEATURE_EXTRACTION_FAILED_MESSAGE,
    LOW_IMAGE_QUALITY_MESSAGE,
    ImageShapeExtractionResult,
)
from app.features.chart_metadata_ocr import LocalChartMetadataExtractor
from app.features.search_intent import HeuristicSearchIntentResolver, SearchIntentResolver
from app.features.candle_window import (
    build_candle_window_feature,
    build_feature_point_window_feature,
    candle_feature_points,
    choose_window_size,
)
from app.repositories.market_data import InMemoryMarketDataRepository, MarketDataRepository, PostgresMarketDataRepository
from app.repositories.market_symbol import InMemoryMarketSymbolRepository, MarketSymbolRepository, PostgresMarketSymbolRepository
from app.repositories.postgres import PostgresConnectionFactory
from app.schemas.analysis import (
    AnalysisSearchRequest,
    AnalysisSearchResponse,
    ChartTarget,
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
from app.search.candidates import (
    CandidateSearchRepository,
    FeatureTableNotFoundError,
    InMemoryCandidateSearchRepository,
    PostgresCandidateSearchRepository,
)
from app.services.ranking_service import RankingService
from app.services.market_symbol_resolver import MarketSymbolResolver, ResolvedMarketSymbol


@dataclass(frozen=True)
class PreparedQuery:
    candles: list[Candle]
    feature: WindowFeature
    source: QuerySourceType
    summary: QuerySummary
    warnings: list[WarningMessage]


@dataclass(frozen=True)
class ResolvedSearchRequest:
    request: AnalysisSearchRequest
    metadata: ExtractedChartMetadata
    market_symbol: ResolvedMarketSymbol | None = None


class AnalysisService:
    def __init__(
        self,
        market_data: MarketDataRepository | None = None,
        candidate_search: CandidateSearchRepository | None = None,
        market_symbol_repository: MarketSymbolRepository | None = None,
        ranking_service: RankingService | None = None,
        metadata_extractor: ChartMetadataExtractor | None = None,
        search_intent_resolver: SearchIntentResolver | None = None,
        image_candle_extractor: ImageCandleExtractor | None = None,
        image_shape_extractor: ImageShapeExtractor | None = None,
        db_min_coverage_ratio: float = 0.7,
        db_start_tolerance_intervals: int = 2,
    ) -> None:
        self.market_data = market_data or InMemoryMarketDataRepository()
        self.candidate_search = candidate_search or InMemoryCandidateSearchRepository()
        self.market_symbol_resolver = MarketSymbolResolver(market_symbol_repository or InMemoryMarketSymbolRepository())
        self.ranking_service = ranking_service or RankingService()
        self.metadata_extractor = metadata_extractor or ChartMetadataExtractor()
        self.search_intent_resolver = search_intent_resolver or HeuristicSearchIntentResolver()
        self.image_candle_extractor = image_candle_extractor or ImageCandleExtractor()
        self.image_shape_extractor = image_shape_extractor or ImageShapeExtractor()
        self.db_min_coverage_ratio = db_min_coverage_ratio
        self.db_start_tolerance_intervals = db_start_tolerance_intervals

    def search(
        self,
        request: AnalysisSearchRequest,
        image_bytes: bytes | None = None,
        image_filename: str | None = None,
    ) -> AnalysisSearchResponse:
        resolved = self._resolve_search_request(
            request=request,
            image_bytes=image_bytes,
            image_filename=image_filename,
        )
        if isinstance(resolved, AnalysisSearchResponse):
            return resolved
        request = resolved.request
        metadata = resolved.metadata
        market_symbol = resolved.market_symbol

        prepared = self._prepare_query(
            request=request,
            metadata=metadata,
            market_symbol=market_symbol,
            image_bytes=image_bytes,
        )
        if isinstance(prepared, AnalysisSearchResponse):
            return prepared
        input_pattern, search_context = _progressive_payload(prepared, request, metadata, market_symbol)

        scope_validation = _validate_scope_requirements(request, metadata)
        if scope_validation is not None:
            return scope_validation.model_copy(update={"input_pattern": input_pattern, "search_context": search_context})

        options = _search_options(request, metadata)

        try:
            candidates = self.candidate_search.search(
                query_feature=prepared.feature,
                interval=metadata.interval or CandleInterval.ONE_HOUR,
                options=options,
            )
        except FeatureTableNotFoundError:
            return AnalysisSearchResponse(
                status=SearchStatus.NOT_FOUND,
                request_id=request.request_id,
                search_profile=request.search_options.search_profile,
                query_source=prepared.source,
                query=prepared.summary,
                search_options=request.search_options,
                input_pattern=input_pattern,
                search_context=search_context,
                result_set=_result_set_from_results([]),
                warnings=[
                    *prepared.warnings,
                    _warning(WarningCode.FEATURE_TABLE_NOT_FOUND, "fixed_window feature table is not available yet"),
                ],
            )
        except RepositoryError:
            return AnalysisSearchResponse(
                status=SearchStatus.FAILED,
                request_id=request.request_id,
                search_profile=request.search_options.search_profile,
                query_source=prepared.source,
                query=prepared.summary,
                search_options=request.search_options,
                input_pattern=input_pattern,
                search_context=search_context,
                warnings=[*prepared.warnings, _warning(WarningCode.CANDIDATE_SEARCH_FAILED)],
            )

        if not candidates:
            return AnalysisSearchResponse(
                status=SearchStatus.NOT_FOUND,
                request_id=request.request_id,
                search_profile=request.search_options.search_profile,
                query_source=prepared.source,
                query=prepared.summary,
                search_options=request.search_options,
                input_pattern=input_pattern,
                search_context=search_context,
                result_set=_result_set_from_results([]),
                warnings=[
                    *prepared.warnings,
                    _warning(WarningCode.LOW_CANDIDATE_COUNT, "primary candidate search returned no results"),
                ],
            )
        ranked_results = self.ranking_service.rerank(
            query_candles=prepared.candles,
            candidates=candidates,
            weights=request.search_options.rerank_weights,
            query_source=prepared.source,
            query_feature=prepared.feature,
        )
        ranked_results = ranked_results[: options.top_k]

        return AnalysisSearchResponse(
            status=SearchStatus.OK,
            request_id=request.request_id,
            search_profile=request.search_options.search_profile,
            query_source=prepared.source,
            query=prepared.summary,
            search_options=request.search_options,
            results=ranked_results,
            input_pattern=input_pattern,
            search_context=search_context,
            result_set=_result_set_from_results(ranked_results),
            warnings=[*prepared.warnings, *_backend_warnings(self.market_data, self.candidate_search)],
        )

    def extract_input_pattern(
        self,
        request: AnalysisSearchRequest,
        image_bytes: bytes | None = None,
        image_filename: str | None = None,
    ) -> InputPatternResponse:
        resolved = self._resolve_search_request(
            request=request,
            image_bytes=image_bytes,
            image_filename=image_filename,
        )
        if isinstance(resolved, AnalysisSearchResponse):
            return _input_pattern_response_from_search_response(resolved)
        request = resolved.request
        metadata = resolved.metadata
        market_symbol = resolved.market_symbol

        prepared = self._prepare_query(
            request=request,
            metadata=metadata,
            market_symbol=market_symbol,
            image_bytes=image_bytes,
        )
        if isinstance(prepared, AnalysisSearchResponse):
            return _input_pattern_response_from_search_response(prepared)

        input_pattern, search_context = _progressive_payload(prepared, request, metadata, market_symbol)
        effective_options = request.search_options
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

    def _resolve_search_request(
        self,
        request: AnalysisSearchRequest,
        image_bytes: bytes | None = None,
        image_filename: str | None = None,
    ) -> ResolvedSearchRequest | AnalysisSearchResponse:
        metadata = self.metadata_extractor.extract(
            request=request,
            image_bytes=image_bytes,
            image_filename=image_filename,
        )
        intent_resolution = self.search_intent_resolver.resolve(request, metadata)
        request = intent_resolution.request
        metadata = intent_resolution.metadata
        if intent_resolution.warnings:
            metadata = replace(metadata, warnings=[*metadata.warnings, *intent_resolution.warnings])

        missing_fields = metadata.missing_fields
        if missing_fields and not image_bytes:
            return AnalysisSearchResponse(
                status=SearchStatus.NEEDS_CLARIFICATION,
                request_id=request.request_id,
                search_profile=request.search_options.search_profile,
                search_options=request.search_options,
                missing_fields=missing_fields,
                warnings=[
                    *metadata.warnings,
                    _warning(WarningCode.MISSING_CHART_METADATA, "required chart metadata is missing"),
                ],
            )

        validation_response = _validate_search_request(request, metadata)
        if validation_response is not None:
            return validation_response

        market_symbol = None
        if metadata.symbol:
            source_market_type_hint = (
                _query_market_type_hint(request)
                if (metadata.asset_class or "crypto").lower() == "crypto"
                else None
            )
            market_symbol = self.market_symbol_resolver.resolve(
                metadata.symbol,
                market_type_hint=source_market_type_hint,
                exchange_hint=metadata.exchange,
            )
            metadata = replace(
                metadata,
                symbol=market_symbol.symbol,
                asset_class=metadata.asset_class or market_symbol.asset_class,
                instrument_type=metadata.instrument_type or market_symbol.instrument_type,
                exchange=market_symbol.exchange or metadata.exchange,
            )

        return ResolvedSearchRequest(request=request, metadata=metadata, market_symbol=market_symbol)

    def search_results(self, request: SearchResultsRequest) -> SearchResultsResponse:
        validation_response = _validate_progressive_search_request(request)
        if validation_response is not None:
            return validation_response

        assert request.search_options.search_profile is not None
        input_interval = _progressive_interval(request)
        missing_fields = _progressive_scope_missing_fields(request, input_interval)
        if missing_fields:
            return SearchResultsResponse(
                status=SearchStatus.NEEDS_CLARIFICATION,
                request_id=request.request_id,
                missing_fields=missing_fields,
                warnings=[_warning(WarningCode.MISSING_CHART_METADATA, "required search scope metadata is missing")],
            )

        window_size = _progressive_window_size(request)
        if window_size not in SUPPORTED_WINDOW_SIZES:
            return SearchResultsResponse(
                status=SearchStatus.INVALID_REQUEST,
                request_id=request.request_id,
                warnings=[_warning(WarningCode.INVALID_SEARCH_OPTION, f"unsupported window_size: {window_size}")],
            )

        query_feature = _feature_from_progressive_request(request)
        options = _progressive_search_options(request, input_interval)
        try:
            candidates = self.candidate_search.search(
                query_feature=query_feature,
                interval=input_interval or CandleInterval.ONE_HOUR,
                options=options,
            )
        except FeatureTableNotFoundError:
            return SearchResultsResponse(
                status=SearchStatus.OK,
                request_id=request.request_id,
                result_set=_result_set_from_results([]),
                warnings=[_warning(WarningCode.FEATURE_TABLE_NOT_FOUND, "fixed_window feature table is not available yet")],
            )
        except RepositoryError:
            return SearchResultsResponse(
                status=SearchStatus.FAILED,
                request_id=request.request_id,
                warnings=[_warning(WarningCode.CANDIDATE_SEARCH_FAILED)],
            )

        if not candidates:
            return SearchResultsResponse(
                status=SearchStatus.OK,
                request_id=request.request_id,
                result_set=_result_set_from_results([]),
                warnings=[_warning(WarningCode.LOW_CANDIDATE_COUNT, "primary candidate search returned no results")],
            )

        ranked_results = self.ranking_service.rerank(
            query_candles=self._query_candles_from_search_context(request.search_context, input_interval),
            candidates=candidates,
            weights=request.search_options.rerank_weights,
            query_source=request.search_context.query_source,
            query_feature=query_feature,
        )
        ranked_results = ranked_results[: options.top_k]
        return SearchResultsResponse(
            status=SearchStatus.OK,
            request_id=request.request_id,
            result_set=_result_set_from_results(ranked_results),
            warnings=_backend_warnings(self.market_data, self.candidate_search),
        )

    def _query_candles_from_search_context(
        self,
        search_context: SearchContext,
        interval: CandleInterval | None,
    ) -> list[Candle]:
        if search_context.query_source != QuerySourceType.DB_OHLCV:
            return []
        if interval is None or search_context.range_start is None or search_context.range_end is None:
            return []
        try:
            return self.market_data.get_candles(
                symbol=search_context.symbol,
                interval=interval,
                start_time=search_context.range_start,
                end_time=search_context.range_end,
            )
        except RepositoryError:
            return []

    def _prepare_query(
        self,
        request: AnalysisSearchRequest,
        metadata: ExtractedChartMetadata,
        market_symbol: ResolvedMarketSymbol | None,
        image_bytes: bytes | None,
    ) -> PreparedQuery | AnalysisSearchResponse:
        query_source = QuerySourceType.DB_OHLCV
        source_warnings = list(metadata.warnings)
        query_feature: WindowFeature | None = None
        query_candles: list[Candle] = []
        db_lookup_attempted = _can_use_db_ohlcv(metadata, market_symbol)
        if db_lookup_attempted:
            assert metadata.symbol is not None
            assert metadata.interval is not None
            assert metadata.date_range is not None
            try:
                query_candles = self.market_data.get_candles(
                    symbol=metadata.symbol,
                    interval=metadata.interval,
                    start_time=metadata.date_range.start_time,
                    end_time=metadata.date_range.end_time,
                )
            except RepositoryError:
                return AnalysisSearchResponse(
                    status=SearchStatus.FAILED,
                    request_id=request.request_id,
                    search_profile=request.search_options.search_profile,
                    search_options=request.search_options,
                    warnings=[_warning(WarningCode.MARKET_DATA_LOOKUP_FAILED)],
                )
        detected_candle_count = len(query_candles)

        if query_candles:
            assert metadata.interval is not None
            assert metadata.date_range is not None
            coverage = _db_coverage(
                candles=query_candles,
                requested_start=metadata.date_range.start_time,
                requested_end=metadata.date_range.end_time,
                interval=metadata.interval,
                min_coverage_ratio=self.db_min_coverage_ratio,
                start_tolerance_intervals=self.db_start_tolerance_intervals,
            )
            if coverage.warning is not None:
                source_warnings.append(coverage.warning)
            if coverage.usable and coverage.missing_tail_intervals > 0:
                patched_feature = self._patch_recent_tail_from_image(
                    metadata=metadata,
                    query_candles=query_candles,
                    image_bytes=image_bytes,
                    requested_window_size=request.search_options.window_size,
                    missing_tail_intervals=coverage.missing_tail_intervals,
                    source_warnings=source_warnings,
                )
                if patched_feature is not None:
                    query_feature = patched_feature
                    query_source = QuerySourceType.DB_OHLCV_WITH_IMAGE_TAIL
                    detected_candle_count = len(query_candles) + coverage.missing_tail_intervals
                else:
                    window_size = request.search_options.window_size or choose_window_size(
                        len(query_candles) + coverage.missing_tail_intervals
                    )
                    validation_response = _validate_window_size(request, window_size)
                    if validation_response is not None:
                        return validation_response
                    return AnalysisSearchResponse(
                        status=SearchStatus.NOT_FOUND,
                        request_id=request.request_id,
                        search_profile=request.search_options.search_profile,
                        query_source=QuerySourceType.DB_OHLCV_WITH_IMAGE_TAIL,
                        query=_query_summary(
                            request=request,
                            metadata=metadata,
                            detected_candle_count=len(query_candles) + coverage.missing_tail_intervals,
                            window_size=window_size,
                        ),
                        search_options=request.search_options,
                        warnings=source_warnings,
                    )
            elif not coverage.usable:
                query_candles = []
                detected_candle_count = 0

        if not query_candles:
            fallback = self._prepare_image_fallback(
                request=request,
                metadata=metadata,
                image_bytes=image_bytes,
                source_warnings=source_warnings,
                db_lookup_attempted=db_lookup_attempted,
            )
            if isinstance(fallback, AnalysisSearchResponse):
                return fallback
            query_candles, query_feature, detected_candle_count = fallback
            query_source = QuerySourceType.IMAGE_EXTRACTED

        if query_feature is None:
            window_size = request.search_options.window_size or choose_window_size(len(query_candles))
            validation_response = _validate_window_size(request, window_size)
            if validation_response is not None:
                return validation_response
            query_feature = build_candle_window_feature(query_candles, window_size=window_size)
        else:
            window_size = query_feature.window_size

        return PreparedQuery(
            candles=query_candles,
            feature=query_feature,
            source=query_source,
            summary=_query_summary(request, metadata, detected_candle_count, window_size),
            warnings=source_warnings,
        )

    def _prepare_image_fallback(
        self,
        request: AnalysisSearchRequest,
        metadata: ExtractedChartMetadata,
        image_bytes: bytes | None,
        source_warnings: list[WarningMessage],
        db_lookup_attempted: bool,
    ) -> tuple[list[Candle], WindowFeature | None, int] | AnalysisSearchResponse:
        requested_window_size = request.search_options.window_size
        if db_lookup_attempted:
            if not any(
                warning.code in {WarningCode.DB_OHLCV_PARTIAL_COVERAGE, WarningCode.DB_OHLCV_RECENT_LAG}
                for warning in source_warnings
            ):
                source_warnings.append(_warning(WarningCode.DB_OHLCV_NOT_FOUND, "db_ohlcv source returned no candles"))
            source_warnings.append(
                _warning(
                    WarningCode.IMAGE_EXTRACTED_FALLBACK,
                    "using image-extracted candle fallback",
                )
            )
        shape_result = self.image_shape_extractor.extract_shape_points(
            metadata=metadata,
            image_bytes=image_bytes,
            target_window_size=requested_window_size,
        )
        source_warnings.extend(shape_result.warnings)
        if shape_result.points and not shape_result.is_usable:
            if not any(warning.code == WarningCode.LOW_IMAGE_QUALITY for warning in source_warnings):
                source_warnings.append(
                    _warning(WarningCode.LOW_IMAGE_QUALITY, LOW_IMAGE_QUALITY_MESSAGE)
                )
            return AnalysisSearchResponse(
                status=SearchStatus.NEEDS_CLARIFICATION,
                request_id=request.request_id,
                search_profile=request.search_options.search_profile,
                query_source=QuerySourceType.IMAGE_EXTRACTED,
                search_options=request.search_options,
                missing_fields=["image"],
                warnings=source_warnings,
            )
        if shape_result.points:
            detected_candle_count = shape_result.quality.candle_count_estimate or len(shape_result.points)
            # The image extractor has already selected a supported fixed-window
            # size using both pixel evidence and reliable daily/weekly metadata.
            window_size = requested_window_size or len(shape_result.points)
            validation_response = _validate_window_size(request, window_size)
            if validation_response is not None:
                return validation_response
            return (
                [],
                build_feature_point_window_feature(
                    shape_result.points,
                    window_size=window_size,
                ),
                detected_candle_count,
            )

        fallback_window_size = (
            requested_window_size
            or _fallback_window_size_from_shape_result(shape_result)
        )
        query_candles = (
            self.image_candle_extractor.extract_candles(
                metadata=metadata,
                image_bytes=image_bytes,
                target_window_size=fallback_window_size,
            )
            if fallback_window_size is not None
            else []
        )
        if not query_candles:
            return AnalysisSearchResponse(
                status=SearchStatus.NEEDS_CLARIFICATION,
                request_id=request.request_id,
                search_profile=request.search_options.search_profile,
                query_source=QuerySourceType.IMAGE_EXTRACTED,
                search_options=request.search_options,
                missing_fields=["image"],
                warnings=_image_extraction_failure_warnings(source_warnings),
            )
        return query_candles, None, len(query_candles)

    def _patch_recent_tail_from_image(
        self,
        metadata: ExtractedChartMetadata,
        query_candles,
        image_bytes: bytes | None,
        requested_window_size: int | None,
        missing_tail_intervals: int,
        source_warnings: list[WarningMessage],
    ) -> WindowFeature | None:
        if missing_tail_intervals <= 0:
            return None
        target_window_size = requested_window_size or choose_window_size(len(query_candles) + missing_tail_intervals)
        shape_result = self.image_shape_extractor.extract_shape_points(
            metadata=metadata,
            image_bytes=image_bytes,
            target_window_size=target_window_size,
        )
        if shape_result.warnings:
            source_warnings.extend(shape_result.warnings)
        if shape_result.points and not shape_result.is_usable:
            source_warnings.append(
                _warning(
                    WarningCode.IMAGE_TAIL_PATCH_FAILED,
                    "image tail patch skipped because image quality is too low",
                )
            )
            return None
        if len(shape_result.points) < missing_tail_intervals:
            source_warnings.append(
                _warning(
                    WarningCode.IMAGE_TAIL_PATCH_FAILED,
                    f"image tail patch requires {missing_tail_intervals} points but got {len(shape_result.points)}",
                )
            )
            return None

        db_points = candle_feature_points(query_candles)
        image_tail_points = _aligned_image_tail_points(
            db_points=db_points,
            image_points=shape_result.points,
            missing_tail_intervals=missing_tail_intervals,
        )
        combined_points = [*db_points, *image_tail_points]
        source_warnings.append(
            _warning(
                WarningCode.IMAGE_TAIL_PATCHED,
                f"patched {missing_tail_intervals} recent missing intervals from image-extracted candle structure",
            )
        )
        return build_feature_point_window_feature(combined_points, window_size=target_window_size)


def _image_extraction_failure_warnings(
    warnings: list[WarningMessage],
) -> list[WarningMessage]:
    normalized = [
        warning
        for warning in warnings
        if warning.code != WarningCode.IMAGE_CANDLE_EXTRACTION_FAILED
    ]
    normalized.append(
        _warning(
            WarningCode.IMAGE_CANDLE_EXTRACTION_FAILED,
            IMAGE_FEATURE_EXTRACTION_FAILED_MESSAGE,
        )
    )
    return normalized


@dataclass(frozen=True)
class DbCoverage:
    usable: bool
    warning: WarningMessage | None = None
    missing_tail_intervals: int = 0


def _can_use_db_ohlcv(
    metadata: ExtractedChartMetadata,
    market_symbol: ResolvedMarketSymbol | None,
) -> bool:
    return bool(
        metadata.symbol
        and metadata.interval is not None
        and metadata.date_range is not None
        and market_symbol is not None
        and market_symbol.asset_class == "crypto"
    )


def _db_coverage(
    candles,
    requested_start: datetime,
    requested_end: datetime,
    interval,
    min_coverage_ratio: float,
    start_tolerance_intervals: int,
) -> DbCoverage:
    if not candles:
        return DbCoverage(usable=False)

    interval_duration = _interval_duration(interval)
    expected_count = max(1, int((requested_end - requested_start) / interval_duration))
    actual_count = len(candles)
    coverage_ratio = actual_count / expected_count
    first_open = candles[0].open_time
    last_close = candles[-1].close_time
    start_gap = max(timedelta(0), first_open - requested_start)
    last_covered_until = max(last_close, candles[-1].open_time + interval_duration)
    end_gap = max(timedelta(0), requested_end - last_covered_until)
    start_tolerance = interval_duration * start_tolerance_intervals
    missing_tail_intervals = ceil(end_gap / interval_duration) if end_gap > timedelta(0) else 0

    if start_gap > start_tolerance or coverage_ratio < min_coverage_ratio:
        return DbCoverage(
            usable=False,
            missing_tail_intervals=missing_tail_intervals,
            warning=_warning(
                WarningCode.DB_OHLCV_PARTIAL_COVERAGE,
                (
                    "db_ohlcv coverage is insufficient: "
                    f"actual={actual_count}, expected~={expected_count}, "
                    f"coverage={coverage_ratio:.2f}, start_gap={start_gap}, end_gap={end_gap}"
                ),
            ),
        )

    if end_gap > timedelta(0):
        return DbCoverage(
            usable=True,
            missing_tail_intervals=max(1, missing_tail_intervals),
            warning=_warning(
                WarningCode.DB_OHLCV_RECENT_LAG,
                f"db_ohlcv coverage is sufficient but tail data is missing: end_gap={end_gap}",
            ),
        )

    return DbCoverage(usable=True)


def _aligned_image_tail_points(
    db_points,
    image_points,
    missing_tail_intervals: int,
):
    image_tail = image_points[-missing_tail_intervals:]
    db_min = min(point.price_level for point in db_points)
    db_max = max(point.price_level for point in db_points)
    image_min = min(point.price_level for point in image_points)
    image_max = max(point.price_level for point in image_points)

    aligned = []
    for point in image_tail:
        if image_max == image_min:
            price_level = db_points[-1].price_level
        else:
            normalized_price = (point.price_level - image_min) / (image_max - image_min)
            price_level = db_min + normalized_price * (db_max - db_min)
        aligned.append(
            type(point)(
                price_level=price_level,
                signed_body_ratio=point.signed_body_ratio,
                upper_wick_ratio=point.upper_wick_ratio,
                lower_wick_ratio=point.lower_wick_ratio,
                volume_ratio=point.volume_ratio,
            )
        )
    return aligned


def _validate_window_size(
    request: AnalysisSearchRequest,
    window_size: int,
) -> AnalysisSearchResponse | None:
    if window_size in SUPPORTED_WINDOW_SIZES:
        return None
    return AnalysisSearchResponse(
        status=SearchStatus.INVALID_REQUEST,
        request_id=request.request_id,
        search_profile=request.search_options.search_profile,
        search_options=request.search_options,
        warnings=[_warning(WarningCode.INVALID_SEARCH_OPTION, f"unsupported window_size: {window_size}")],
    )


def _validate_search_request(
    request: AnalysisSearchRequest,
    metadata: ExtractedChartMetadata,
) -> AnalysisSearchResponse | None:
    if request.search_options.search_profile is None:
        return AnalysisSearchResponse(
            status=SearchStatus.INVALID_REQUEST,
            request_id=request.request_id,
            search_options=request.search_options,
            warnings=[_warning(WarningCode.INVALID_SEARCH_OPTION, "search_options.search_profile is required")],
        )

    if request.search_options.search_profile != SearchProfile.FIXED_WINDOW:
        return AnalysisSearchResponse(
            status=SearchStatus.INVALID_REQUEST,
            request_id=request.request_id,
            search_profile=request.search_options.search_profile,
            search_options=request.search_options,
            warnings=[_warning(WarningCode.INVALID_SEARCH_OPTION, "only fixed_window search is enabled in MVP")],
        )

    if request.search_options.distance_metric != DistanceMetric.L2:
        return AnalysisSearchResponse(
            status=SearchStatus.INVALID_REQUEST,
            request_id=request.request_id,
            search_profile=request.search_options.search_profile,
            search_options=request.search_options,
            warnings=[
                _warning(
                    WarningCode.INVALID_SEARCH_OPTION,
                    "distance_metric=cosine is reserved for future experiments; only l2 is currently supported",
                )
            ],
        )

    if metadata.date_range and metadata.date_range.end_time <= metadata.date_range.start_time:
        return AnalysisSearchResponse(
            status=SearchStatus.INVALID_REQUEST,
            request_id=request.request_id,
            search_profile=request.search_options.search_profile,
            search_options=request.search_options,
            warnings=[_warning(WarningCode.INVALID_SEARCH_OPTION, "date_range.end_time must be after date_range.start_time")],
        )

    return None


def _validate_progressive_search_request(
    request: SearchResultsRequest,
) -> SearchResultsResponse | None:
    if request.search_options.search_profile is None:
        return SearchResultsResponse(
            status=SearchStatus.INVALID_REQUEST,
            request_id=request.request_id,
            warnings=[_warning(WarningCode.INVALID_SEARCH_OPTION, "search_options.search_profile is required")],
        )

    if request.search_options.search_profile != SearchProfile.FIXED_WINDOW:
        return SearchResultsResponse(
            status=SearchStatus.INVALID_REQUEST,
            request_id=request.request_id,
            warnings=[_warning(WarningCode.INVALID_SEARCH_OPTION, "only fixed_window search is enabled in MVP")],
        )

    if request.search_options.distance_metric != DistanceMetric.L2:
        return SearchResultsResponse(
            status=SearchStatus.INVALID_REQUEST,
            request_id=request.request_id,
            warnings=[
                _warning(
                    WarningCode.INVALID_SEARCH_OPTION,
                    "distance_metric=cosine is reserved for future experiments; only l2 is currently supported",
                )
            ],
        )

    if request.search_context.request_id != request.request_id:
        return SearchResultsResponse(
            status=SearchStatus.INVALID_REQUEST,
            request_id=request.request_id,
            warnings=[
                _warning(
                    WarningCode.INVALID_SEARCH_OPTION,
                    "request_id must match search_context.request_id",
                )
            ],
        )

    if request.search_context.search_profile != request.search_options.search_profile:
        return SearchResultsResponse(
            status=SearchStatus.INVALID_REQUEST,
            request_id=request.request_id,
            warnings=[
                _warning(
                    WarningCode.INVALID_SEARCH_OPTION,
                    "search_options.search_profile must match search_context.searchProfile",
                )
            ],
        )

    if request.search_context.distance_metric != request.search_options.distance_metric:
        return SearchResultsResponse(
            status=SearchStatus.INVALID_REQUEST,
            request_id=request.request_id,
            warnings=[
                _warning(
                    WarningCode.INVALID_SEARCH_OPTION,
                    "search_options.distance_metric must match search_context.distanceMetric",
                )
            ],
        )

    if request.search_context.feature_version != FEATURE_VERSION:
        return SearchResultsResponse(
            status=SearchStatus.INVALID_REQUEST,
            request_id=request.request_id,
            warnings=[
                _warning(
                    WarningCode.INVALID_SEARCH_OPTION,
                    (
                        "search_context.featureVersion is incompatible with the current search feature: "
                        f"expected={FEATURE_VERSION}, actual={request.search_context.feature_version}"
                    ),
                )
            ],
        )

    if (
        request.search_options.window_size is not None
        and request.search_options.window_size != request.search_context.window_size
    ):
        return SearchResultsResponse(
            status=SearchStatus.INVALID_REQUEST,
            request_id=request.request_id,
            warnings=[
                _warning(
                    WarningCode.INVALID_SEARCH_OPTION,
                    "search_options.window_size must match search_context.windowSize",
                )
            ],
        )

    if not request.search_context.feature_vector:
        return SearchResultsResponse(
            status=SearchStatus.NOT_FOUND,
            request_id=request.request_id,
            warnings=[_warning(WarningCode.IMAGE_CANDLE_EXTRACTION_FAILED, "search_context has no feature_vector")],
        )
    expected_dimension = request.search_context.window_size * PER_CANDLE_FEATURE_COUNT
    if len(request.search_context.feature_vector) != expected_dimension:
        return SearchResultsResponse(
            status=SearchStatus.INVALID_REQUEST,
            request_id=request.request_id,
            warnings=[
                _warning(
                    WarningCode.INVALID_SEARCH_OPTION,
                    (
                        "search_context.feature_vector dimension mismatch: "
                        f"expected={expected_dimension}, actual={len(request.search_context.feature_vector)}"
                    ),
                )
            ],
        )

    return None


def _query_summary(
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


def _input_pattern_response_from_search_response(response: AnalysisSearchResponse) -> InputPatternResponse:
    return InputPatternResponse(
        status=response.status,
        request_id=response.request_id,
        input_pattern=response.input_pattern,
        search_context=response.search_context,
        warnings=response.warnings,
        missing_fields=response.missing_fields,
    )


def _fallback_window_size_from_shape_result(
    shape_result: ImageShapeExtractionResult,
) -> int | None:
    if shape_result.quality.candle_count_estimate is not None:
        return choose_window_size(shape_result.quality.candle_count_estimate)
    return None


def _input_pattern_from_prepared(
    prepared: PreparedQuery,
    request: AnalysisSearchRequest,
    metadata: ExtractedChartMetadata,
    market_symbol: ResolvedMarketSymbol | None,
) -> InputPattern:
    source_chart = _source_chart(metadata, market_symbol)
    legacy_identity = None
    if market_symbol is not None and market_symbol.asset_class == "crypto" and metadata.symbol:
        legacy_identity = _market_identity(
            symbol=metadata.symbol,
            market_type=_query_market_type(request, market_symbol),
            exchange=metadata.exchange,
            market_symbol=market_symbol,
        )
    price_levels = prepared.feature.vector[0::4]
    points = [
        PatternPoint(x=index, y=round(float(value), 6))
        for index, value in enumerate(price_levels)
    ]
    return InputPattern(
        asset_class=legacy_identity["asset_class"] if legacy_identity else source_chart.asset_class,
        market=legacy_identity["market"] if legacy_identity else (source_chart.exchange or "unknown"),
        symbol=source_chart.symbol,
        exchange=legacy_identity["exchange"] if legacy_identity else source_chart.exchange,
        timeframe=source_chart.interval.value if source_chart.interval else None,
        instrument_type=legacy_identity["instrument_type"] if legacy_identity else source_chart.instrument_type,
        product_form=source_chart.product_form,
        data_provider=(
            legacy_identity["data_provider"]
            if legacy_identity
            else (source_chart.exchange.lower() if source_chart.exchange else None)
        ),
        point_count=len(points),
        extraction_confidence=_input_pattern_confidence(metadata, prepared.source),
        extraction_method=_extraction_method(prepared.source),
        source_chart=source_chart,
        points=points,
    )


def _progressive_payload(
    prepared: PreparedQuery,
    request: AnalysisSearchRequest,
    metadata: ExtractedChartMetadata,
    market_symbol: ResolvedMarketSymbol | None,
) -> tuple[InputPattern, SearchContext]:
    return (
        _input_pattern_from_prepared(prepared, request, metadata, market_symbol),
        _search_context_from_prepared(prepared, request, metadata, market_symbol),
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
        symbol=prepared.summary.symbol,
        timeframe=prepared.summary.interval.value if prepared.summary.interval else None,
        market_type=_query_market_type(request, market_symbol),
        asset_class=_query_asset_class(metadata),
        instrument_type=metadata.instrument_type,
        product_form=_query_product_form(metadata),
        range_start=prepared.summary.range_start,
        range_end=prepared.summary.range_end,
        query_source=prepared.source,
        search_profile=request.search_options.search_profile,
        window_size=prepared.feature.window_size,
        distance_metric=request.search_options.distance_metric,
        feature_version=prepared.feature.feature_version,
        feature_vector=[float(value) for value in prepared.feature.vector],
        source_chart=_source_chart(metadata, market_symbol),
    )


def _input_pattern_confidence(
    metadata: ExtractedChartMetadata,
    source: QuerySourceType,
) -> float:
    if metadata.confidence is not None:
        return round(_clamp(float(metadata.confidence), 0.0, 1.0), 6)
    if source == QuerySourceType.DB_OHLCV:
        return 1.0
    if source == QuerySourceType.DB_OHLCV_WITH_IMAGE_TAIL:
        return 0.85
    return 0.7


def _extraction_method(source: QuerySourceType) -> ExtractionMethod:
    if source == QuerySourceType.DB_OHLCV:
        return ExtractionMethod.DATABASE
    if source == QuerySourceType.DB_OHLCV_WITH_IMAGE_TAIL:
        return ExtractionMethod.DATABASE_WITH_IMAGE_TAIL
    return ExtractionMethod.IMAGE_FALLBACK


def _progressive_interval(request: SearchResultsRequest) -> CandleInterval | None:
    if not request.search_context.timeframe:
        return None
    try:
        return CandleInterval(request.search_context.timeframe)
    except (TypeError, ValueError):
        return None


def _progressive_window_size(request: SearchResultsRequest) -> int:
    return request.search_context.window_size


def _feature_from_progressive_request(
    request: SearchResultsRequest,
) -> WindowFeature:
    return WindowFeature(
        window_size=request.search_context.window_size,
        dimension=len(request.search_context.feature_vector),
        feature_version=request.search_context.feature_version,
        vector=[float(value) for value in request.search_context.feature_vector],
    )


def _progressive_scope_missing_fields(
    request: SearchResultsRequest,
    input_interval: CandleInterval | None,
) -> list[str]:
    missing_fields: list[str] = []
    filters = request.search_options.filters
    if filters.symbol_mode == SymbolMode.SAME_SYMBOL_ONLY and not request.search_context.symbol:
        missing_fields.append("symbol")
    if filters.timeframe_mode in {TimeframeMode.EXACT_TIMEFRAME, TimeframeMode.SAME_TIME_UNIT} and input_interval is None:
        missing_fields.append("timeframe")
    if filters.asset_scope == AssetScope.SAME_ASSET_CLASS and not _context_asset_class(request.search_context):
        missing_fields.append("asset_class")
    if (
        filters.instrument_type_scope == InstrumentTypeScope.SAME_INSTRUMENT_TYPE
        and not _known_instrument_type(request.search_context.instrument_type)
    ):
        missing_fields.append("instrument_type")
    if filters.product_form_scope == ProductFormScope.SAME_PRODUCT_FORM and not _context_product_form(request.search_context):
        missing_fields.append("product_form")
    return missing_fields


def _progressive_search_options(
    request: SearchResultsRequest,
    input_interval: CandleInterval | None,
) -> SearchOptions:
    filters = request.search_options.filters
    market_types = tuple(market_type.upper() for market_type in filters.market_types)
    return SearchOptions(
        search_profile=request.search_options.search_profile,
        top_k=request.search_options.top_k,
        candidate_pool_size=_candidate_pool_size(request.search_options.top_k),
        distance_metric=request.search_options.distance_metric,
        candidate_intervals=_candidate_intervals(filters.timeframe_mode, input_interval),
        market_types=market_types,
        asset_classes=_scope_values(
            filters.asset_scope == AssetScope.SAME_ASSET_CLASS,
            _context_asset_class(request.search_context),
        ),
        instrument_types=_scope_values(
            filters.instrument_type_scope == InstrumentTypeScope.SAME_INSTRUMENT_TYPE,
            _known_instrument_type(request.search_context.instrument_type),
        ),
        product_forms=_product_form_scope_values(
            filters.product_form_scope == ProductFormScope.SAME_PRODUCT_FORM,
            _context_product_form(request.search_context),
        ),
        include_symbols=_include_symbols(filters.symbol_mode, request.search_context.symbol),
        start_time_from=filters.start_time_from,
        end_time_to=filters.end_time_to,
        exclude_symbols=tuple(symbol.upper() for symbol in filters.exclude_symbols),
        min_avg_quote_volume=filters.min_avg_quote_volume,
        min_max_quote_volume=filters.min_max_quote_volume,
        min_total_quote_volume=filters.min_total_quote_volume,
        min_volume_spike_ratio=filters.min_volume_spike_ratio,
    )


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


def _query_market_type_hint(request: AnalysisSearchRequest) -> str | None:
    market_types = request.search_options.filters.market_types
    return market_types[0].upper() if market_types else None


def _query_market_type(
    request: AnalysisSearchRequest,
    market_symbol: ResolvedMarketSymbol | None = None,
) -> str | None:
    if market_symbol is None or market_symbol.asset_class != "crypto":
        return None
    return _query_market_type_hint(request) or market_symbol.market_type


def _source_chart(
    metadata: ExtractedChartMetadata,
    market_symbol: ResolvedMarketSymbol | None,
) -> SourceChart:
    asset_class = _normalize_asset_class(
        metadata.asset_class or (market_symbol.asset_class if market_symbol else None)
    ) or "unknown"
    exchange = metadata.exchange or (market_symbol.exchange if market_symbol else None)
    instrument_type = metadata.instrument_type or (market_symbol.instrument_type if market_symbol else None)
    product_form = metadata.product_form
    if product_form is None:
        inferred_product_form = product_form_for_instrument_type(instrument_type)
        product_form = None if inferred_product_form == ProductForm.UNKNOWN else inferred_product_form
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
    symbol: str,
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
        "market": f"{resolved_exchange.upper()}_{_market_type_slug(normalized_market_type).upper()}",
        "exchange": resolved_exchange.upper(),
        "instrument_type": market_symbol.instrument_type,
        "data_provider": (market_symbol.data_provider or resolved_exchange).lower(),
        "listing_id": market_symbol.listing_id or listing_id_for_market(
            exchange=resolved_exchange,
            market_type=normalized_market_type,
            symbol=symbol,
        ),
    }


def _market_type_slug(market_type: str) -> str:
    return {
        "USD_M_FUTURES": "usdt_futures",
        "COIN_M_FUTURES": "coin_futures",
        "SPOT": "spot",
    }.get(market_type.upper(), market_type.lower())


def _context_asset_class(search_context: SearchContext) -> str | None:
    if search_context.asset_class and search_context.asset_class != "unknown":
        return _normalize_asset_class(search_context.asset_class)
    if search_context.source_chart and search_context.source_chart.asset_class != "unknown":
        return _normalize_asset_class(search_context.source_chart.asset_class)
    if search_context.market_type:
        return "crypto"
    if search_context.symbol and search_context.symbol.upper().endswith(("USDT", "BTC", "ETH")):
        return "crypto"
    return None


def _context_product_form(search_context: SearchContext) -> ProductForm | None:
    if search_context.product_form and search_context.product_form != ProductForm.UNKNOWN:
        return search_context.product_form
    if search_context.source_chart and search_context.source_chart.product_form:
        if search_context.source_chart.product_form != ProductForm.UNKNOWN:
            return search_context.source_chart.product_form
    inferred = product_form_for_instrument_type(search_context.instrument_type)
    return None if inferred == ProductForm.UNKNOWN else inferred


def _clamp(value: float, lower: float, upper: float) -> float:
    return max(lower, min(upper, value))


def _validate_scope_requirements(
    request: AnalysisSearchRequest,
    metadata: ExtractedChartMetadata,
) -> AnalysisSearchResponse | None:
    missing_fields: list[str] = []
    filters = request.search_options.filters
    if filters.symbol_mode == SymbolMode.SAME_SYMBOL_ONLY and not metadata.symbol:
        missing_fields.append("symbol")
    if filters.timeframe_mode in {TimeframeMode.EXACT_TIMEFRAME, TimeframeMode.SAME_TIME_UNIT} and metadata.interval is None:
        missing_fields.append("interval")
    if filters.asset_scope == AssetScope.SAME_ASSET_CLASS and not _query_asset_class(metadata):
        missing_fields.append("asset_class")
    if (
        filters.instrument_type_scope == InstrumentTypeScope.SAME_INSTRUMENT_TYPE
        and not _known_instrument_type(metadata.instrument_type)
    ):
        missing_fields.append("instrument_type")
    if filters.product_form_scope == ProductFormScope.SAME_PRODUCT_FORM and _query_product_form(metadata) is None:
        missing_fields.append("product_form")

    if not missing_fields:
        return None

    return AnalysisSearchResponse(
        status=SearchStatus.NEEDS_CLARIFICATION,
        request_id=request.request_id,
        search_profile=request.search_options.search_profile,
        search_options=request.search_options,
        missing_fields=missing_fields,
        warnings=[_warning(WarningCode.MISSING_CHART_METADATA, "required search scope metadata is missing")],
    )


def _search_options(request: AnalysisSearchRequest, metadata: ExtractedChartMetadata) -> SearchOptions:
    filters = request.search_options.filters
    market_types = tuple(market_type.upper() for market_type in filters.market_types)
    return SearchOptions(
        search_profile=request.search_options.search_profile,
        top_k=request.search_options.top_k,
        candidate_pool_size=_candidate_pool_size(request.search_options.top_k),
        distance_metric=request.search_options.distance_metric,
        candidate_intervals=_candidate_intervals(filters.timeframe_mode, metadata.interval),
        market_types=market_types,
        asset_classes=_scope_values(
            filters.asset_scope == AssetScope.SAME_ASSET_CLASS,
            _query_asset_class(metadata),
        ),
        instrument_types=_scope_values(
            filters.instrument_type_scope == InstrumentTypeScope.SAME_INSTRUMENT_TYPE,
            _known_instrument_type(metadata.instrument_type),
        ),
        product_forms=_product_form_scope_values(
            filters.product_form_scope == ProductFormScope.SAME_PRODUCT_FORM,
            _query_product_form(metadata),
        ),
        include_symbols=_include_symbols(filters.symbol_mode, metadata.symbol),
        start_time_from=filters.start_time_from,
        end_time_to=filters.end_time_to,
        exclude_symbols=tuple(symbol.upper() for symbol in filters.exclude_symbols),
        min_avg_quote_volume=filters.min_avg_quote_volume,
        min_max_quote_volume=filters.min_max_quote_volume,
        min_total_quote_volume=filters.min_total_quote_volume,
        min_volume_spike_ratio=filters.min_volume_spike_ratio,
    )


def _candidate_pool_size(result_limit: int) -> int:
    return result_limit * CANDIDATE_POOL_MULTIPLIER


def _candidate_intervals(
    timeframe_mode: TimeframeMode,
    query_interval: CandleInterval | None,
) -> tuple[CandleInterval, ...]:
    if timeframe_mode == TimeframeMode.ANY_TIMEFRAME:
        return tuple(CandleInterval)
    assert query_interval is not None
    if timeframe_mode == TimeframeMode.EXACT_TIMEFRAME:
        return (query_interval,)
    return tuple(
        interval
        for interval in CandleInterval
        if _time_unit(interval) == _time_unit(query_interval)
    )


def _time_unit(interval: CandleInterval) -> str:
    if interval in MINUTE_CANDLE_INTERVALS:
        return "minute"
    if interval in {CandleInterval.ONE_HOUR, CandleInterval.FOUR_HOURS}:
        return "hour"
    if interval in {CandleInterval.ONE_DAY, CandleInterval.THREE_DAYS}:
        return "day"
    return "week"


def _include_symbols(
    symbol_mode: SymbolMode,
    query_symbol: str | None,
) -> tuple[str, ...]:
    if symbol_mode != SymbolMode.SAME_SYMBOL_ONLY:
        return ()
    assert query_symbol is not None
    return (query_symbol.upper(),)


def _query_asset_class(metadata: ExtractedChartMetadata) -> str | None:
    if metadata.asset_class:
        return _normalize_asset_class(metadata.asset_class)
    if metadata.symbol and metadata.symbol.upper().endswith(("USDT", "USDC", "USD", "FDUSD", "BUSD", "BTC", "ETH")):
        return "crypto"
    return None


def _query_product_form(metadata: ExtractedChartMetadata) -> ProductForm | None:
    if metadata.product_form and metadata.product_form != ProductForm.UNKNOWN:
        return metadata.product_form
    inferred = product_form_for_instrument_type(metadata.instrument_type)
    return None if inferred == ProductForm.UNKNOWN else inferred


def _known_instrument_type(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip().lower()
    return None if normalized in {"", "unknown"} else normalized


def _normalize_asset_class(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip().lower()
    if normalized in {"", "unknown"}:
        return None
    return {
        "stock": "equity",
        "stocks": "equity",
        "equities": "equity",
    }.get(normalized, normalized)


def _scope_values(enabled: bool, value: str | None) -> tuple[str, ...]:
    if not enabled:
        return ()
    assert value is not None
    return (value.lower(),)


def _product_form_scope_values(
    enabled: bool,
    value: ProductForm | None,
) -> tuple[ProductForm, ...]:
    if not enabled:
        return ()
    assert value is not None
    return (value,)


def create_analysis_service(
    settings: Settings | None = None,
    *,
    openai_client: OpenAIClient | None = None,
) -> AnalysisService:
    resolved_settings = settings or get_settings()
    backend = resolved_settings.search_repository_backend.lower()
    if backend not in {"auto", "memory", "postgres"}:
        raise ValueError(f"unsupported SEARCH_REPOSITORY_BACKEND: {backend}")

    should_use_postgres = backend == "postgres" or (
        backend == "auto" and resolved_settings.database_url is not None
    )
    if should_use_postgres:
        connection_factory = PostgresConnectionFactory(resolved_settings)
        return AnalysisService(
            market_data=PostgresMarketDataRepository(connection_factory),
            candidate_search=PostgresCandidateSearchRepository(connection_factory),
            market_symbol_repository=PostgresMarketSymbolRepository(connection_factory),
            metadata_extractor=_metadata_extractor(resolved_settings, openai_client),
            search_intent_resolver=_search_intent_resolver(resolved_settings, openai_client),
            db_min_coverage_ratio=resolved_settings.db_min_coverage_ratio,
            db_start_tolerance_intervals=resolved_settings.db_start_tolerance_intervals,
        )

    return AnalysisService(
        metadata_extractor=_metadata_extractor(resolved_settings, openai_client),
        search_intent_resolver=_search_intent_resolver(resolved_settings, openai_client),
        db_min_coverage_ratio=resolved_settings.db_min_coverage_ratio,
        db_start_tolerance_intervals=resolved_settings.db_start_tolerance_intervals,
    )


def _metadata_extractor(
    settings: Settings,
    openai_client: OpenAIClient | None = None,
) -> ChartMetadataExtractor:
    backend = settings.metadata_extractor_backend.lower()
    local_extractor = LocalChartMetadataExtractor(default_timezone=settings.openai_metadata_timezone)
    if backend in {"local_ocr", "heuristic"}:
        return local_extractor
    if backend not in {"hybrid", "openai"}:
        raise ValueError(f"unsupported METADATA_EXTRACTOR_BACKEND: {backend}")
    if not settings.openai_api_key:
        if backend == "hybrid":
            return local_extractor
        raise ValueError("OPENAI_API_KEY is required when METADATA_EXTRACTOR_BACKEND=openai")
    return OpenAIChartMetadataExtractor(
        api_key=settings.openai_api_key,
        model=settings.openai_metadata_model,
        timeout_seconds=settings.openai_request_timeout_seconds,
        default_timezone=settings.openai_metadata_timezone,
        fallback_extractor=local_extractor,
        client=openai_client,
    )


def _search_intent_resolver(
    settings: Settings,
    openai_client: OpenAIClient | None = None,
) -> SearchIntentResolver:
    backend = settings.search_intent_resolver_backend.lower()
    if backend == "heuristic":
        return HeuristicSearchIntentResolver()
    if backend == "openai":
        if not settings.openai_api_key:
            raise ValueError("OPENAI_API_KEY is required when SEARCH_INTENT_RESOLVER_BACKEND=openai")
        return OpenAISearchIntentResolver(
            api_key=settings.openai_api_key,
            model=settings.openai_intent_model,
            timeout_seconds=settings.openai_request_timeout_seconds,
            default_timezone=settings.openai_metadata_timezone,
            client=openai_client,
        )
    raise ValueError(f"unsupported SEARCH_INTENT_RESOLVER_BACKEND: {backend}")


def _backend_warnings(
    market_data: MarketDataRepository,
    candidate_search: CandidateSearchRepository,
) -> list[WarningMessage]:
    if isinstance(market_data, InMemoryMarketDataRepository) or isinstance(
        candidate_search, InMemoryCandidateSearchRepository
    ):
        return [
            _warning(
                WarningCode.DEVELOPMENT_ADAPTER,
                "using in-memory development adapters instead of production DB/pgvector",
            )
        ]
    return []


def _warning(code: WarningCode, message: str | None = None) -> WarningMessage:
    return WarningMessage(code=code, message=message)
