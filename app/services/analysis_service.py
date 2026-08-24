from app.core.config import Settings, get_settings
from app.clients.openai_client import OpenAIClient
from app.clients.openai_metadata import OpenAIChartMetadataExtractor
from app.clients.openai_search_intent import OpenAISearchIntentResolver
from app.domain.enums import (
    CandleInterval,
    DistanceMetric,
    QuerySourceType,
    SearchProfile,
    SearchStatus,
    WarningCode,
)
from app.domain.models import (
    FEATURE_VERSION,
    PER_CANDLE_FEATURE_COUNT,
    SUPPORTED_WINDOW_SIZES,
    Candle,
    WindowFeature,
)
from app.features.chart_metadata import ChartMetadataExtractor, ExtractedChartMetadata
from app.features.chart_shape import ImageCandleExtractor, ImageShapeExtractor
from app.features.chart_metadata_ocr import LocalChartMetadataExtractor
from app.features.search_intent import HeuristicSearchIntentResolver, SearchIntentResolver
from app.repositories.market_data import InMemoryMarketDataRepository, MarketDataRepository, PostgresMarketDataRepository
from app.repositories.market_symbol import InMemoryMarketSymbolRepository, MarketSymbolRepository, PostgresMarketSymbolRepository
from app.repositories.postgres import PostgresConnectionFactory
from app.schemas.analysis import (
    AnalysisSearchRequest,
    AnalysisSearchResponse,
    InputPatternResponse,
    SearchContext,
    SearchResultsRequest,
    SearchResultsResponse,
    WarningMessage,
)
from app.search.candidates import (
    CandidateSearchRepository,
    InMemoryCandidateSearchRepository,
    PostgresCandidateSearchRepository,
)
from app.services.ranking_service import RankingService
from app.services.query_preparation import QueryPreparationService
from app.services.search_request_resolver import SearchRequestResolver
from app.services.search_response_mapper import SearchResponseMapper
from app.services.search_execution import SearchExecutionService
from app.services.search_options import (
    integrated_scope_missing_fields,
    integrated_search_options as _search_options,
    progressive_scope_missing_fields as _progressive_scope_missing_fields,
    progressive_search_options as _progressive_search_options,
)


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
        resolved_metadata_extractor = metadata_extractor or ChartMetadataExtractor()
        resolved_intent_resolver = search_intent_resolver or HeuristicSearchIntentResolver()
        self.request_resolver = SearchRequestResolver(
            metadata_extractor=resolved_metadata_extractor,
            search_intent_resolver=resolved_intent_resolver,
            market_symbol_repository=market_symbol_repository or InMemoryMarketSymbolRepository(),
        )
        self.market_symbol_resolver = self.request_resolver.market_symbol_resolver
        self.ranking_service = ranking_service or RankingService()
        self.search_execution = SearchExecutionService(
            candidate_search=self.candidate_search,
            ranking_service=self.ranking_service,
        )
        self.metadata_extractor = resolved_metadata_extractor
        self.search_intent_resolver = resolved_intent_resolver
        self.image_candle_extractor = image_candle_extractor or ImageCandleExtractor()
        self.image_shape_extractor = image_shape_extractor or ImageShapeExtractor()
        self.db_min_coverage_ratio = db_min_coverage_ratio
        self.db_start_tolerance_intervals = db_start_tolerance_intervals
        self.query_preparation = QueryPreparationService(
            market_data=self.market_data,
            image_candle_extractor=self.image_candle_extractor,
            image_shape_extractor=self.image_shape_extractor,
            db_min_coverage_ratio=db_min_coverage_ratio,
            db_start_tolerance_intervals=db_start_tolerance_intervals,
        )
        self.response_mapper = SearchResponseMapper()

    def search(
        self,
        request: AnalysisSearchRequest,
        image_bytes: bytes | None = None,
        image_filename: str | None = None,
    ) -> AnalysisSearchResponse:
        resolved = self.request_resolver.resolve(
            request=request,
            image_bytes=image_bytes,
            image_filename=image_filename,
        )
        if isinstance(resolved, AnalysisSearchResponse):
            return resolved
        request = resolved.request
        metadata = resolved.metadata
        market_symbol = resolved.market_symbol

        scope_validation = _validate_scope_requirements(request, metadata)
        if scope_validation is not None:
            return scope_validation

        prepared = self.query_preparation.prepare(
            request=request,
            metadata=metadata,
            market_symbol=market_symbol,
            image_bytes=image_bytes,
        )
        if isinstance(prepared, AnalysisSearchResponse):
            return prepared
        input_pattern, search_context = self.response_mapper.progressive_payload(
            prepared=prepared,
            request=request,
            metadata=metadata,
            market_symbol=market_symbol,
        )

        options = _search_options(request, metadata)

        execution = self.search_execution.execute(
            query_feature=prepared.feature,
            query_candle_loader=lambda: prepared.candles,
            interval=metadata.interval or CandleInterval.ONE_HOUR,
            options=options,
            rerank_weights=request.search_options.rerank_weights,
            query_source=prepared.source,
        )

        return self.response_mapper.integrated_response(
            request=request,
            prepared=prepared,
            execution=execution,
            input_pattern=input_pattern,
            search_context=search_context,
            backend_warnings=(
                _backend_warnings(self.market_data, self.candidate_search)
                if execution.status == SearchStatus.OK
                else []
            ),
        )

    def extract_input_pattern(
        self,
        request: AnalysisSearchRequest,
        image_bytes: bytes | None = None,
        image_filename: str | None = None,
    ) -> InputPatternResponse:
        resolved = self.request_resolver.resolve(
            request=request,
            image_bytes=image_bytes,
            image_filename=image_filename,
        )
        if isinstance(resolved, AnalysisSearchResponse):
            return self.response_mapper.input_pattern_failure(resolved)
        request = resolved.request
        metadata = resolved.metadata
        market_symbol = resolved.market_symbol

        scope_validation = _validate_scope_requirements(request, metadata)
        if scope_validation is not None:
            return self.response_mapper.input_pattern_failure(scope_validation)

        prepared = self.query_preparation.prepare(
            request=request,
            metadata=metadata,
            market_symbol=market_symbol,
            image_bytes=image_bytes,
        )
        if isinstance(prepared, AnalysisSearchResponse):
            return self.response_mapper.input_pattern_failure(prepared)

        return self.response_mapper.input_pattern_success(
            request=request,
            prepared=prepared,
            metadata=metadata,
            market_symbol=market_symbol,
        )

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
        execution = self.search_execution.execute(
            query_feature=query_feature,
            query_candle_loader=lambda: self._query_candles_from_search_context(
                request.search_context,
                input_interval,
            ),
            interval=input_interval or CandleInterval.ONE_HOUR,
            options=options,
            rerank_weights=request.search_options.rerank_weights,
            query_source=request.search_context.query_source,
        )
        return self.response_mapper.progressive_results_response(
            request=request,
            execution=execution,
            backend_warnings=(
                _backend_warnings(self.market_data, self.candidate_search)
                if execution.status == SearchStatus.OK
                else []
            ),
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
        source_exchange = (
            search_context.source_chart.exchange
            if search_context.source_chart is not None
            else None
        )
        if not search_context.symbol or not search_context.market_type or not source_exchange:
            return []
        return self.market_data.get_candles(
            symbol=search_context.symbol,
            interval=interval,
            start_time=search_context.range_start,
            end_time=search_context.range_end,
            exchange=source_exchange,
            market_type=search_context.market_type,
        )

    def _patch_recent_tail_from_image(
        self,
        metadata: ExtractedChartMetadata,
        query_candles,
        image_bytes: bytes | None,
        requested_window_size: int | None,
        missing_tail_intervals: int,
        source_warnings: list[WarningMessage],
    ) -> WindowFeature | None:
        return self.query_preparation.patch_recent_tail_from_image(
            metadata=metadata,
            query_candles=query_candles,
            image_bytes=image_bytes,
            requested_window_size=requested_window_size,
            missing_tail_intervals=missing_tail_intervals,
            source_warnings=source_warnings,
        )

    def _prepare_image_fallback(
        self,
        request: AnalysisSearchRequest,
        metadata: ExtractedChartMetadata,
        image_bytes: bytes | None,
        source_warnings: list[WarningMessage],
        db_lookup_attempted: bool,
    ) -> tuple[list[Candle], WindowFeature | None, int] | AnalysisSearchResponse:
        return self.query_preparation.prepare_image_fallback(
            request=request,
            metadata=metadata,
            image_bytes=image_bytes,
            source_warnings=source_warnings,
            db_lookup_attempted=db_lookup_attempted,
        )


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


def _validate_scope_requirements(
    request: AnalysisSearchRequest,
    metadata: ExtractedChartMetadata,
) -> AnalysisSearchResponse | None:
    missing_fields = integrated_scope_missing_fields(request, metadata)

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


def create_analysis_service(
    settings: Settings | None = None,
    *,
    openai_client: OpenAIClient | None = None,
    postgres_connection_factory: PostgresConnectionFactory | None = None,
) -> AnalysisService:
    resolved_settings = settings or get_settings()
    backend = resolved_settings.search_repository_backend.lower()
    if backend not in {"auto", "memory", "postgres"}:
        raise ValueError(f"unsupported SEARCH_REPOSITORY_BACKEND: {backend}")

    should_use_postgres = backend == "postgres" or (
        backend == "auto" and resolved_settings.database_url is not None
    )
    if should_use_postgres:
        connection_factory = postgres_connection_factory or PostgresConnectionFactory(
            resolved_settings
        )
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
