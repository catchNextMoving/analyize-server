from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from math import ceil

from app.core.config import Settings, get_settings
from app.clients.openai_metadata import OpenAIChartMetadataExtractor
from app.clients.openai_search_intent import OpenAISearchIntentResolver
from app.domain.enums import (
    AssetScope,
    CandleInterval,
    DistanceMetric,
    InstrumentTypeScope,
    QuerySourceType,
    ResultSetStatus,
    SearchProfile,
    SearchStatus,
    SymbolMode,
    TimeframeMode,
    WarningCode,
)
from app.domain.models import PER_CANDLE_FEATURE_COUNT, SUPPORTED_WINDOW_SIZES, Candle, SearchOptions, WindowFeature
from app.features.chart_metadata import ChartMetadataExtractor, ExtractedChartMetadata
from app.features.chart_shape import ImageCandleExtractor, ImageShapeExtractor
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
    ResultMarket,
    ResultSet,
    ResultTimeWindow,
    SearchContext,
    SearchResultsRequest,
    SearchResultsResponse,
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
        db_min_coverage_ratio: float = 0.8,
        db_allowed_recent_missing_intervals: int = 2,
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
        self.db_allowed_recent_missing_intervals = db_allowed_recent_missing_intervals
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

        assert metadata.symbol is not None
        assert metadata.interval is not None
        assert metadata.date_range is not None

        prepared = self._prepare_query(
            request=request,
            metadata=metadata,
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
                interval=metadata.interval,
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
        except Exception:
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
            image_bytes=image_bytes,
        )
        if isinstance(prepared, AnalysisSearchResponse):
            return _input_pattern_response_from_search_response(prepared)

        input_pattern, search_context = _progressive_payload(prepared, request, metadata, market_symbol)
        return InputPatternResponse(
            status=SearchStatus.OK,
            request_id=request.request_id,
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
        if missing_fields:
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

        market_symbol = self.market_symbol_resolver.resolve(
            metadata.symbol,
            market_type_hint=_query_market_type_hint(request),
            exchange_hint=metadata.exchange,
        )
        metadata = replace(
            metadata,
            symbol=market_symbol.symbol,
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
        except Exception:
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
        except Exception:
            return []

    def _prepare_query(
        self,
        request: AnalysisSearchRequest,
        metadata: ExtractedChartMetadata,
        image_bytes: bytes | None,
    ) -> PreparedQuery | AnalysisSearchResponse:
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
        except Exception:
            return AnalysisSearchResponse(
                status=SearchStatus.FAILED,
                request_id=request.request_id,
                search_profile=request.search_options.search_profile,
                search_options=request.search_options,
                warnings=[_warning(WarningCode.MARKET_DATA_LOOKUP_FAILED)],
            )

        query_source = QuerySourceType.DB_OHLCV
        source_warnings = list(metadata.warnings)
        query_feature: WindowFeature | None = None
        detected_candle_count = len(query_candles)

        if query_candles:
            coverage = _db_coverage(
                candles=query_candles,
                requested_start=metadata.date_range.start_time,
                requested_end=metadata.date_range.end_time,
                interval=metadata.interval,
                min_coverage_ratio=self.db_min_coverage_ratio,
                allowed_recent_missing_intervals=self.db_allowed_recent_missing_intervals,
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
    ) -> tuple[list[Candle], WindowFeature | None, int] | AnalysisSearchResponse:
        fallback_window_size = request.search_options.window_size or 48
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
            target_window_size=fallback_window_size,
        )
        source_warnings.extend(shape_result.warnings)
        if shape_result.points:
            detected_candle_count = len(shape_result.points)
            window_size = request.search_options.window_size or choose_window_size(detected_candle_count)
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

        query_candles = self.image_candle_extractor.extract_candles(
            metadata=metadata,
            image_bytes=image_bytes,
            target_window_size=fallback_window_size,
        )
        if not query_candles:
            return AnalysisSearchResponse(
                status=SearchStatus.NOT_FOUND,
                request_id=request.request_id,
                search_profile=request.search_options.search_profile,
                query_source=QuerySourceType.IMAGE_EXTRACTED,
                search_options=request.search_options,
                warnings=[
                    *source_warnings,
                    _warning(WarningCode.IMAGE_CANDLE_EXTRACTION_FAILED, "image extraction returned no usable candle structure"),
                ],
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


@dataclass(frozen=True)
class DbCoverage:
    usable: bool
    warning: WarningMessage | None = None
    missing_tail_intervals: int = 0


def _db_coverage(
    candles,
    requested_start: datetime,
    requested_end: datetime,
    interval,
    min_coverage_ratio: float,
    allowed_recent_missing_intervals: int,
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
    end_gap = max(timedelta(0), requested_end - last_close)
    start_tolerance = interval_duration * start_tolerance_intervals
    recent_lag_tolerance = interval_duration * allowed_recent_missing_intervals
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

    if end_gap > recent_lag_tolerance:
        return DbCoverage(
            usable=False,
            missing_tail_intervals=missing_tail_intervals,
            warning=_warning(
                WarningCode.DB_OHLCV_PARTIAL_COVERAGE,
                (
                    "db_ohlcv tail gap is larger than allowed recent lag: "
                    f"actual={actual_count}, expected~={expected_count}, end_gap={end_gap}"
                ),
            ),
        )

    if end_gap > timedelta(0):
        return DbCoverage(
            usable=True,
            missing_tail_intervals=max(1, missing_tail_intervals),
            warning=_warning(
                WarningCode.DB_OHLCV_RECENT_LAG,
                f"db_ohlcv is missing recent tail data within tolerance: end_gap={end_gap}",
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


def _interval_duration(interval) -> timedelta:
    return {
        "1h": timedelta(hours=1),
        "4h": timedelta(hours=4),
        "1d": timedelta(days=1),
        "3d": timedelta(days=3),
        "1w": timedelta(days=7),
    }[interval.value]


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
    assert metadata.symbol is not None
    assert metadata.interval is not None
    assert metadata.date_range is not None
    assert request.search_options.search_profile is not None
    return QuerySummary(
        symbol=metadata.symbol,
        interval=metadata.interval,
        range_start=metadata.date_range.start_time,
        range_end=metadata.date_range.end_time,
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


def _input_pattern_from_prepared(
    prepared: PreparedQuery,
    request: AnalysisSearchRequest,
    metadata: ExtractedChartMetadata,
    market_symbol: ResolvedMarketSymbol | None,
) -> InputPattern:
    market_identity = _market_identity(
        symbol=prepared.summary.symbol,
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
        asset_class=market_identity["asset_class"],
        market=market_identity["market"],
        symbol=prepared.summary.symbol,
        exchange=market_identity["exchange"],
        timeframe=prepared.summary.interval.value,
        instrument_type=market_identity["instrument_type"],
        data_provider=market_identity["data_provider"],
        point_count=len(points),
        extraction_confidence=_input_pattern_confidence(metadata, prepared.source),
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
        _search_context_from_prepared(prepared, request, market_symbol),
    )


def _search_context_from_prepared(
    prepared: PreparedQuery,
    request: AnalysisSearchRequest,
    market_symbol: ResolvedMarketSymbol | None,
) -> SearchContext:
    assert request.search_options.search_profile is not None
    return SearchContext(
        request_id=request.request_id,
        symbol=prepared.summary.symbol,
        timeframe=prepared.summary.interval.value,
        market_type=_query_market_type(request, market_symbol),
        range_start=prepared.summary.range_start,
        range_end=prepared.summary.range_end,
        query_source=prepared.source,
        search_profile=request.search_options.search_profile,
        window_size=prepared.feature.window_size,
        distance_metric=request.search_options.distance_metric,
        feature_version=prepared.feature.feature_version,
        feature_vector=[float(value) for value in prepared.feature.vector],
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


def _progressive_interval(request: SearchResultsRequest) -> CandleInterval | None:
    try:
        return CandleInterval(request.search_context.timeframe)
    except ValueError:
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
    if filters.instrument_type_scope == InstrumentTypeScope.SAME_INSTRUMENT_TYPE and not request.search_context.market_type:
        missing_fields.append("instrument_type")
    return missing_fields


def _progressive_search_options(
    request: SearchResultsRequest,
    input_interval: CandleInterval | None,
) -> SearchOptions:
    filters = request.search_options.filters
    market_types = tuple(market_type.upper() for market_type in filters.market_types)
    if filters.instrument_type_scope == InstrumentTypeScope.SAME_INSTRUMENT_TYPE:
        instrument_market_types = _market_types_for_market_type(request.search_context.market_type)
        assert instrument_market_types is not None
        market_types = _intersect_market_types(market_types, instrument_market_types)

    return SearchOptions(
        search_profile=request.search_options.search_profile,
        top_k=request.search_options.top_k,
        distance_metric=request.search_options.distance_metric,
        candidate_intervals=_candidate_intervals(filters.timeframe_mode, input_interval),
        market_types=market_types,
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
    market_type = result.metadata.market_type or "USD_M_FUTURES"
    market_identity = _market_identity(
        symbol=result.symbol,
        market_type=market_type,
        exchange=None,
    )
    start_time = _epoch_seconds(result.start_time)
    end_time = _epoch_seconds(result.end_time)
    market = ResultMarket(
        listing_id=market_identity["listing_id"],
        symbol=result.symbol,
        display_name=result.symbol,
        timeframe=result.interval.value,
    )
    chart_target = ChartTarget(
        listing_id=market_identity["listing_id"],
        timeframe=result.interval.value,
        start_time=start_time,
        end_time=end_time,
        highlight_start_time=start_time,
        highlight_end_time=end_time,
    )
    return ProgressiveSearchResult(
        rank=result.rank,
        similarity_score=result.score,
        market=market,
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
) -> str:
    return _query_market_type_hint(request) or (market_symbol.market_type if market_symbol else None) or "USD_M_FUTURES"


def _market_identity(
    symbol: str,
    market_type: str | None,
    exchange: str | None,
    market_symbol: ResolvedMarketSymbol | None = None,
) -> dict[str, str]:
    if market_symbol is not None:
        normalized_market_type = (market_type or market_symbol.market_type or "USD_M_FUTURES").upper()
        resolved_exchange = market_symbol.exchange or exchange or "BINANCE"
        return {
            "asset_class": market_symbol.asset_class,
            "market": f"{resolved_exchange.upper()}_{_market_type_slug(normalized_market_type).upper()}",
            "exchange": resolved_exchange.upper(),
            "instrument_type": market_symbol.instrument_type,
            "data_provider": (market_symbol.data_provider or resolved_exchange).lower(),
            "listing_id": market_symbol.listing_id or _spring_listing_id(resolved_exchange, normalized_market_type, symbol),
        }

    normalized_exchange = (exchange or "BINANCE").upper()
    normalized_market_type = (market_type or "USD_M_FUTURES").upper()
    market_slug = _market_type_slug(normalized_market_type)
    return {
        "asset_class": _fallback_asset_class(symbol, normalized_exchange),
        "market": f"{normalized_exchange}_{market_slug.upper()}",
        "exchange": normalized_exchange,
        "instrument_type": _display_instrument_type(normalized_market_type),
        "data_provider": normalized_exchange.lower(),
        "listing_id": _spring_listing_id(normalized_exchange, normalized_market_type, symbol),
    }


def _fallback_asset_class(symbol: str, exchange: str) -> str:
    if exchange in {"BINANCE", "BYBIT", "OKX", "UPBIT", "BITHUMB", "COINBASE"}:
        return "crypto"
    if symbol.upper().endswith(("USDT", "USDC", "USD", "FDUSD", "BUSD", "BTC", "ETH")):
        return "crypto"
    return "unknown"


def _market_type_slug(market_type: str) -> str:
    return {
        "USD_M_FUTURES": "usdt_futures",
        "COIN_M_FUTURES": "coin_futures",
        "SPOT": "spot",
    }.get(market_type.upper(), market_type.lower())


def _spring_listing_id(
    exchange: str,
    market_type: str,
    symbol: str,
) -> str:
    exchange_slug = exchange.lower()
    market_slug = {
        "USD_M_FUTURES": "perp",
        "COIN_M_FUTURES": "coinm-perp",
        "SPOT": "spot",
    }.get(market_type.upper(), market_type.lower().replace("_", "-"))
    return f"{exchange_slug}-{market_slug}-{symbol.lower()}"


def _market_types_for_instrument_type(instrument_type: str | None) -> tuple[str, ...] | None:
    if instrument_type is None:
        return None
    normalized = instrument_type.lower()
    if normalized == "spot":
        return ("SPOT",)
    if normalized in {"perpetual", "future", "futures"}:
        return ("USD_M_FUTURES", "COIN_M_FUTURES")
    return None


def _market_types_for_market_type(market_type: str | None) -> tuple[str, ...] | None:
    if market_type is None:
        return None
    instrument_type = _instrument_type(market_type.upper())
    if instrument_type is None:
        return None
    return _market_types_for_instrument_type(instrument_type)


def _context_asset_class(search_context: SearchContext) -> str | None:
    if search_context.market_type:
        return "crypto"
    if search_context.symbol.upper().endswith(("USDT", "BTC", "ETH")):
        return "crypto"
    return None


def _display_instrument_type(market_type: str) -> str:
    if market_type.upper() == "SPOT":
        return "spot"
    if market_type.upper() == "USD_M_FUTURES":
        return "perpetual"
    if market_type.upper() == "COIN_M_FUTURES":
        return "futures"
    return "unknown"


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
    if filters.instrument_type_scope == InstrumentTypeScope.SAME_INSTRUMENT_TYPE and _query_instrument_market_types(request) is None:
        missing_fields.append("instrument_type")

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
    if filters.instrument_type_scope == InstrumentTypeScope.SAME_INSTRUMENT_TYPE:
        instrument_market_types = _query_instrument_market_types(request)
        assert instrument_market_types is not None
        market_types = _intersect_market_types(market_types, instrument_market_types)

    return SearchOptions(
        search_profile=request.search_options.search_profile,
        top_k=request.search_options.top_k,
        distance_metric=request.search_options.distance_metric,
        candidate_intervals=_candidate_intervals(filters.timeframe_mode, metadata.interval),
        market_types=market_types,
        include_symbols=_include_symbols(filters.symbol_mode, metadata.symbol),
        start_time_from=filters.start_time_from,
        end_time_to=filters.end_time_to,
        exclude_symbols=tuple(symbol.upper() for symbol in filters.exclude_symbols),
        min_avg_quote_volume=filters.min_avg_quote_volume,
        min_max_quote_volume=filters.min_max_quote_volume,
        min_total_quote_volume=filters.min_total_quote_volume,
        min_volume_spike_ratio=filters.min_volume_spike_ratio,
    )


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
    if metadata.symbol:
        return "CRYPTO"
    return None


def _query_instrument_market_types(request: AnalysisSearchRequest) -> tuple[str, ...] | None:
    market_types = tuple(market_type.upper() for market_type in request.search_options.filters.market_types)
    if not market_types:
        return None
    instrument_types = {_instrument_type(market_type) for market_type in market_types}
    if None in instrument_types or len(instrument_types) != 1:
        return None
    instrument_type = next(iter(instrument_types))
    if instrument_type == "spot":
        return ("SPOT",)
    return ("USD_M_FUTURES", "COIN_M_FUTURES")


def _instrument_type(market_type: str) -> str | None:
    if market_type == "SPOT":
        return "spot"
    if market_type in {"USD_M_FUTURES", "COIN_M_FUTURES"}:
        return "futures"
    return None


def _intersect_market_types(
    current: tuple[str, ...],
    allowed: tuple[str, ...],
) -> tuple[str, ...]:
    if not current:
        return allowed
    allowed_set = set(allowed)
    return tuple(market_type for market_type in current if market_type in allowed_set)


def create_analysis_service(settings: Settings | None = None) -> AnalysisService:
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
            metadata_extractor=_metadata_extractor(resolved_settings),
            search_intent_resolver=_search_intent_resolver(resolved_settings),
            db_min_coverage_ratio=resolved_settings.db_min_coverage_ratio,
            db_allowed_recent_missing_intervals=resolved_settings.db_allowed_recent_missing_intervals,
            db_start_tolerance_intervals=resolved_settings.db_start_tolerance_intervals,
        )

    return AnalysisService(
        metadata_extractor=_metadata_extractor(resolved_settings),
        search_intent_resolver=_search_intent_resolver(resolved_settings),
        db_min_coverage_ratio=resolved_settings.db_min_coverage_ratio,
        db_allowed_recent_missing_intervals=resolved_settings.db_allowed_recent_missing_intervals,
        db_start_tolerance_intervals=resolved_settings.db_start_tolerance_intervals,
    )


def _metadata_extractor(settings: Settings) -> ChartMetadataExtractor:
    backend = settings.metadata_extractor_backend.lower()
    if backend == "heuristic":
        return ChartMetadataExtractor()
    if backend == "local_ocr":
        return LocalChartMetadataExtractor(default_timezone=settings.openai_metadata_timezone)
    if backend == "openai":
        if not settings.openai_api_key:
            raise ValueError("OPENAI_API_KEY is required when METADATA_EXTRACTOR_BACKEND=openai")
        return OpenAIChartMetadataExtractor(
            api_key=settings.openai_api_key,
            model=settings.openai_metadata_model,
            timeout_seconds=settings.openai_request_timeout_seconds,
            default_timezone=settings.openai_metadata_timezone,
        )
    raise ValueError(f"unsupported METADATA_EXTRACTOR_BACKEND: {backend}")


def _search_intent_resolver(settings: Settings) -> SearchIntentResolver:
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
        )
    raise ValueError(f"unsupported SEARCH_INTENT_RESOLVER_BACKEND: {backend}")


def _backend_warnings(
    market_data: MarketDataRepository,
    candidate_search: CandidateSearchRepository,
) -> list[str]:
    if isinstance(market_data, InMemoryMarketDataRepository) or isinstance(
        candidate_search, InMemoryCandidateSearchRepository
    ):
        return [_warning(WarningCode.DEVELOPMENT_ADAPTER, "using in-memory development adapters instead of production DB/pgvector")]
    return []


def _warning(code: WarningCode, message: str | None = None) -> WarningMessage:
    return WarningMessage(code=code, message=message)
