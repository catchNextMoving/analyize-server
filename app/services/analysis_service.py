from app.core.config import Settings, get_settings
from app.clients.openai_metadata import OpenAIChartMetadataExtractor
from app.domain.enums import QuerySourceType, SearchProfile, SearchStatus, WarningCode
from app.domain.models import SUPPORTED_WINDOW_SIZES, SearchOptions, WindowFeature
from app.features.chart_image import (
    ChartMetadataExtractor,
    ExtractedChartMetadata,
    ImageCandleExtractor,
    ImageShapeExtractor,
)
from app.features.candle_window import (
    build_candle_window_feature,
    build_feature_point_window_feature,
    choose_window_size,
)
from app.repositories.market_data import InMemoryMarketDataRepository, MarketDataRepository, PostgresMarketDataRepository
from app.repositories.postgres import PostgresConnectionFactory
from app.schemas.analysis import (
    AnalysisSearchRequest,
    AnalysisSearchResponse,
    QuerySummary,
    WarningMessage,
)
from app.search.candidates import (
    CandidateSearchRepository,
    FeatureTableNotFoundError,
    InMemoryCandidateSearchRepository,
    PostgresCandidateSearchRepository,
)
from app.services.ranking_service import RankingService


class AnalysisService:
    def __init__(
        self,
        market_data: MarketDataRepository | None = None,
        candidate_search: CandidateSearchRepository | None = None,
        ranking_service: RankingService | None = None,
        metadata_extractor: ChartMetadataExtractor | None = None,
        image_candle_extractor: ImageCandleExtractor | None = None,
        image_shape_extractor: ImageShapeExtractor | None = None,
    ) -> None:
        self.market_data = market_data or InMemoryMarketDataRepository()
        self.candidate_search = candidate_search or InMemoryCandidateSearchRepository()
        self.ranking_service = ranking_service or RankingService()
        self.metadata_extractor = metadata_extractor or ChartMetadataExtractor()
        self.image_candle_extractor = image_candle_extractor or ImageCandleExtractor()
        self.image_shape_extractor = image_shape_extractor or ImageShapeExtractor()

    def search(
        self,
        request: AnalysisSearchRequest,
        image_bytes: bytes | None = None,
        image_filename: str | None = None,
    ) -> AnalysisSearchResponse:
        metadata = self.metadata_extractor.extract(
            request=request,
            image_bytes=image_bytes,
            image_filename=image_filename,
        )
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

        if metadata.date_range and metadata.date_range.end_time <= metadata.date_range.start_time:
            return AnalysisSearchResponse(
                status=SearchStatus.INVALID_REQUEST,
                request_id=request.request_id,
                search_profile=request.search_options.search_profile,
                search_options=request.search_options,
                warnings=[_warning(WarningCode.INVALID_SEARCH_OPTION, "date_range.end_time must be after date_range.start_time")],
            )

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
        if not query_candles:
            fallback_window_size = request.search_options.window_size or 48
            query_source = QuerySourceType.IMAGE_EXTRACTED
            source_warnings.extend(
                [
                    _warning(WarningCode.DB_OHLCV_NOT_FOUND, "db_ohlcv source returned no candles"),
                    _warning(WarningCode.IMAGE_EXTRACTED_FALLBACK, "using image-extracted candle fallback"),
                ]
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
                query_feature = build_feature_point_window_feature(
                    shape_result.points,
                    window_size=window_size,
                )
            else:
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
                        query_source=query_source,
                        search_options=request.search_options,
                        warnings=[
                            *source_warnings,
                            _warning(WarningCode.IMAGE_CANDLE_EXTRACTION_FAILED, "image extraction returned no usable candle structure"),
                        ],
                    )
                detected_candle_count = len(query_candles)

        if query_feature is None:
            window_size = request.search_options.window_size or choose_window_size(len(query_candles))
            validation_response = _validate_window_size(request, window_size)
            if validation_response is not None:
                return validation_response
            query_feature = build_candle_window_feature(query_candles, window_size=window_size)
        else:
            window_size = query_feature.window_size
        query_summary = _query_summary(request, metadata, detected_candle_count, window_size)
        options = SearchOptions(
            search_profile=request.search_options.search_profile,
            top_k=request.search_options.top_k,
            distance_metric=request.search_options.distance_metric,
            min_quote_volume=request.search_options.filters.min_quote_volume,
            min_avg_quote_volume=request.search_options.filters.min_avg_quote_volume,
            min_total_quote_volume=request.search_options.filters.min_total_quote_volume,
            market_types=tuple(market_type.upper() for market_type in request.search_options.filters.market_types),
            start_time_from=request.search_options.filters.start_time_from,
            end_time_to=request.search_options.filters.end_time_to,
            exclude_symbols=tuple(symbol.upper() for symbol in request.search_options.filters.exclude_symbols),
        )

        try:
            candidates = self.candidate_search.search(
                query_feature=query_feature,
                interval=metadata.interval,
                options=options,
            )
        except FeatureTableNotFoundError:
            return AnalysisSearchResponse(
                status=SearchStatus.NOT_FOUND,
                request_id=request.request_id,
                search_profile=request.search_options.search_profile,
                query_source=query_source,
                query=query_summary,
                search_options=request.search_options,
                warnings=[
                    *source_warnings,
                    _warning(WarningCode.FEATURE_TABLE_NOT_FOUND, "fixed_window feature table is not available yet"),
                ],
            )
        except Exception:
            return AnalysisSearchResponse(
                status=SearchStatus.FAILED,
                request_id=request.request_id,
                search_profile=request.search_options.search_profile,
                query_source=query_source,
                query=query_summary,
                search_options=request.search_options,
                warnings=[*source_warnings, _warning(WarningCode.CANDIDATE_SEARCH_FAILED)],
            )

        if not candidates:
            return AnalysisSearchResponse(
                status=SearchStatus.NOT_FOUND,
                request_id=request.request_id,
                search_profile=request.search_options.search_profile,
                query_source=query_source,
                query=query_summary,
                search_options=request.search_options,
                warnings=[
                    *source_warnings,
                    _warning(WarningCode.LOW_CANDIDATE_COUNT, "primary candidate search returned no results"),
                ],
            )
        ranked_results = self.ranking_service.rerank(
            query_candles=query_candles,
            candidates=candidates,
            weights=request.search_options.rerank_weights,
            query_source=query_source,
            query_feature=query_feature,
        )

        return AnalysisSearchResponse(
            status=SearchStatus.OK,
            request_id=request.request_id,
            search_profile=request.search_options.search_profile,
            query_source=query_source,
            query=query_summary,
            search_options=request.search_options,
            results=ranked_results,
            warnings=[*source_warnings, *_backend_warnings(self.market_data, self.candidate_search)],
        )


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
            metadata_extractor=_metadata_extractor(resolved_settings),
        )

    return AnalysisService(metadata_extractor=_metadata_extractor(resolved_settings))


def _metadata_extractor(settings: Settings) -> ChartMetadataExtractor:
    backend = settings.metadata_extractor_backend.lower()
    if backend == "heuristic":
        return ChartMetadataExtractor()
    if backend == "openai":
        if not settings.openai_api_key:
            raise ValueError("OPENAI_API_KEY is required when METADATA_EXTRACTOR_BACKEND=openai")
        return OpenAIChartMetadataExtractor(
            api_key=settings.openai_api_key,
            model=settings.openai_metadata_model,
            timeout_seconds=settings.openai_request_timeout_seconds,
        )
    raise ValueError(f"unsupported METADATA_EXTRACTOR_BACKEND: {backend}")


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
