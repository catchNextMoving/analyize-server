from app.core.config import Settings, get_settings
from app.domain.enums import QuerySourceType, SearchStatus
from app.domain.models import SUPPORTED_WINDOW_SIZES, SearchOptions
from app.features.candle_window import build_candle_window_feature, choose_window_size
from app.repositories.market_data import InMemoryMarketDataRepository, MarketDataRepository, PostgresMarketDataRepository
from app.repositories.postgres import PostgresConnectionFactory
from app.schemas.analysis import (
    AnalysisSearchRequest,
    AnalysisSearchResponse,
    DetectedMetadata,
    QueryFeatureSummary,
)
from app.search.candidates import CandidateSearchRepository, InMemoryCandidateSearchRepository, PostgresCandidateSearchRepository
from app.services.ranking_service import RankingService


class AnalysisService:
    def __init__(
        self,
        market_data: MarketDataRepository | None = None,
        candidate_search: CandidateSearchRepository | None = None,
        ranking_service: RankingService | None = None,
    ) -> None:
        self.market_data = market_data or InMemoryMarketDataRepository()
        self.candidate_search = candidate_search or InMemoryCandidateSearchRepository()
        self.ranking_service = ranking_service or RankingService()

    def search(self, request: AnalysisSearchRequest) -> AnalysisSearchResponse:
        missing_fields = _missing_required_fields(request)
        detected_metadata = DetectedMetadata(
            symbol=request.symbol,
            interval=request.interval,
            date_range=request.date_range,
        )
        if missing_fields:
            return AnalysisSearchResponse(
                status=SearchStatus.NEEDS_CLARIFICATION,
                request_id=request.request_id,
                missing_fields=missing_fields,
                detected_metadata=detected_metadata,
                warnings=["required chart metadata is missing"],
            )

        if request.date_range and request.date_range.end_time <= request.date_range.start_time:
            return AnalysisSearchResponse(
                status=SearchStatus.INVALID_REQUEST,
                request_id=request.request_id,
                detected_metadata=detected_metadata,
                warnings=["date_range.end_time must be after date_range.start_time"],
            )

        assert request.symbol is not None
        assert request.interval is not None
        assert request.date_range is not None

        try:
            query_candles = self.market_data.get_candles(
                symbol=request.symbol,
                interval=request.interval,
                start_time=request.date_range.start_time,
                end_time=request.date_range.end_time,
            )
        except Exception:
            return AnalysisSearchResponse(
                status=SearchStatus.FAILED,
                request_id=request.request_id,
                detected_metadata=detected_metadata,
                warnings=["market_data_lookup_failed"],
            )
        if not query_candles:
            return AnalysisSearchResponse(
                status=SearchStatus.NOT_FOUND,
                request_id=request.request_id,
                detected_metadata=detected_metadata,
                warnings=[
                    "db_ohlcv source returned no candles",
                    "image_extracted fallback is not implemented yet",
                ],
            )

        window_size = request.search_options.window_size or choose_window_size(len(query_candles))
        if window_size not in SUPPORTED_WINDOW_SIZES:
            return AnalysisSearchResponse(
                status=SearchStatus.INVALID_REQUEST,
                request_id=request.request_id,
                detected_metadata=detected_metadata,
                warnings=[f"unsupported window_size: {window_size}"],
            )
        query_feature = build_candle_window_feature(query_candles, window_size=window_size)
        options = SearchOptions(
            top_k=request.search_options.top_k,
            distance_metric=request.search_options.distance_metric,
            min_quote_volume=request.search_options.filters.min_quote_volume,
            exclude_symbols=tuple(symbol.upper() for symbol in request.search_options.filters.exclude_symbols),
        )

        try:
            candidates = self.candidate_search.search(
                query_feature=query_feature,
                interval=request.interval,
                options=options,
            )
        except Exception:
            return AnalysisSearchResponse(
                status=SearchStatus.FAILED,
                request_id=request.request_id,
                detected_metadata=detected_metadata,
                query_features=QueryFeatureSummary(
                    source=QuerySourceType.DB_OHLCV,
                    window_size=query_feature.window_size,
                    dimension=query_feature.dimension,
                    feature_version=query_feature.feature_version,
                    candle_count=len(query_candles),
                ),
                warnings=["candidate_search_failed"],
            )

        if not candidates:
            return AnalysisSearchResponse(
                status=SearchStatus.NOT_FOUND,
                request_id=request.request_id,
                detected_metadata=detected_metadata,
                query_features=QueryFeatureSummary(
                    source=QuerySourceType.DB_OHLCV,
                    window_size=query_feature.window_size,
                    dimension=query_feature.dimension,
                    feature_version=query_feature.feature_version,
                    candle_count=len(query_candles),
                ),
                warnings=["primary_candidate_search_returned_no_results"],
            )
        ranked_results = self.ranking_service.rerank(
            query_candles=query_candles,
            candidates=candidates,
            weights=request.search_options.rerank_weights,
        )

        return AnalysisSearchResponse(
            status=SearchStatus.OK,
            request_id=request.request_id,
            detected_metadata=detected_metadata,
            query_features=QueryFeatureSummary(
                source=QuerySourceType.DB_OHLCV,
                window_size=query_feature.window_size,
                dimension=query_feature.dimension,
                feature_version=query_feature.feature_version,
                candle_count=len(query_candles),
            ),
            candidate_results=ranked_results,
            ranking_explanation={
                "score_range": "0.0 to 1.0; larger means more similar",
                "primary_candidate_count": len(candidates),
            },
            warnings=_backend_warnings(self.market_data, self.candidate_search),
        )


def _missing_required_fields(request: AnalysisSearchRequest) -> list[str]:
    missing_fields: list[str] = []
    if not request.symbol:
        missing_fields.append("symbol")
    if request.interval is None:
        missing_fields.append("interval")
    if request.date_range is None:
        missing_fields.append("date_range")
    return missing_fields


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
        )

    return AnalysisService()


def _backend_warnings(
    market_data: MarketDataRepository,
    candidate_search: CandidateSearchRepository,
) -> list[str]:
    if isinstance(market_data, InMemoryMarketDataRepository) or isinstance(
        candidate_search, InMemoryCandidateSearchRepository
    ):
        return ["using in-memory development adapters instead of production DB/pgvector"]
    return []
