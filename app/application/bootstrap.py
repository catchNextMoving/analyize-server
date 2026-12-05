from app.adapters.openai_client import OpenAIClient
from app.adapters.postgres import PostgresConnectionFactory
from app.application.analysis_service import AnalysisService
from app.application.pipeline_policy import resolve_pipeline_defaults
from app.application.progressive.checkpoint import SearchCheckpointBuilder
from app.application.progressive.progressive_contract import (
    ProgressiveContractValidator,
)
from app.application.progressive.restoration import QueryCandleLoader
from app.application.request import SearchRequestResolver
from app.application.responses import SearchResponseMapper
from app.chart_interpretation.adapters.openai_metadata import (
    OpenAIChartMetadataExtractor,
)
from app.chart_interpretation.image.chart_image_validation import (
    LocalChartImageValidator,
)
from app.chart_interpretation.metadata.chart_metadata import ChartMetadataExtractor
from app.chart_interpretation.metadata.chart_metadata_ocr import (
    LocalChartMetadataExtractor,
)
from app.chart_interpretation.metadata.ocr_runtime import get_rapid_ocr_engine_pool
from app.chart_interpretation.shape.chart_shape import ImageShapeExtractor
from app.core.config import Settings, get_settings
from app.market_data.adapters.memory_candles import InMemoryMarketDataRepository
from app.market_data.adapters.memory_symbols import InMemoryMarketSymbolRepository
from app.market_data.adapters.postgres_candles import PostgresMarketDataRepository
from app.market_data.adapters.postgres_symbols import PostgresMarketSymbolRepository
from app.market_data.ports import MarketDataRepository, MarketSymbolRepository
from app.market_data.resolver import MarketSymbolResolver
from app.query_preparation.assembly import QueryFeatureAssembler
from app.query_preparation.preparation import QueryPreparationService
from app.query_preparation.source import QuerySourceResolver
from app.search_intent.adapters.openai_search_intent import OpenAISearchIntentResolver
from app.search_intent.resolution import (
    HeuristicSearchIntentResolver,
    SearchIntentResolver,
)
from app.similarity_search.adapters.memory import InMemoryCandidateSearchRepository
from app.similarity_search.adapters.memory_v2 import InMemoryV2CandidateSearchRepository
from app.similarity_search.adapters.postgres import PostgresCandidateSearchRepository
from app.similarity_search.adapters.postgres_v2 import (
    PostgresV2CandidateSearchRepository,
)
from app.similarity_search.diversity import select_diverse_results
from app.similarity_search.engine_registry import SearchEngineRuntime
from app.similarity_search.execution import SearchExecutionService
from app.similarity_search.ports import CandidateSearchRepository
from app.similarity_search.ranking import RankingService
from app.similarity_search.ranking_v2 import V2RankingStrategy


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
        return build_analysis_service(
            market_data=PostgresMarketDataRepository(connection_factory),
            candidate_search=PostgresCandidateSearchRepository(connection_factory),
            v2_candidate_search=PostgresV2CandidateSearchRepository(
                connection_factory,
                retrieval_mode=resolved_settings.search_retrieval_mode,
                window_index_root=resolved_settings.search_window_index_root,
                hnsw_ef_search=resolved_settings.search_hnsw_ef_search,
                hnsw_max_scan_tuples=resolved_settings.search_hnsw_max_scan_tuples,
            ),
            market_symbol_repository=PostgresMarketSymbolRepository(connection_factory),
            metadata_extractor=_metadata_extractor(resolved_settings, openai_client),
            search_intent_resolver=_search_intent_resolver(
                resolved_settings, openai_client
            ),
            db_min_coverage_ratio=resolved_settings.db_min_coverage_ratio,
            db_start_tolerance_intervals=resolved_settings.db_start_tolerance_intervals,
        )

    return build_analysis_service(
        metadata_extractor=_metadata_extractor(resolved_settings, openai_client),
        search_intent_resolver=_search_intent_resolver(
            resolved_settings, openai_client
        ),
        db_min_coverage_ratio=resolved_settings.db_min_coverage_ratio,
        db_start_tolerance_intervals=resolved_settings.db_start_tolerance_intervals,
    )


def _metadata_extractor(
    settings: Settings,
    openai_client: OpenAIClient | None = None,
) -> ChartMetadataExtractor:
    backend = settings.metadata_extractor_backend.lower()
    local_extractor = LocalChartMetadataExtractor(
        default_timezone=settings.openai_metadata_timezone,
        ocr_engine=get_rapid_ocr_engine_pool(
            settings.ocr_engine_pool_size,
            settings.ocr_onnx_intra_op_threads,
            settings.ocr_onnx_inter_op_threads,
        ),
    )
    if backend in {"local_ocr", "heuristic"}:
        return local_extractor
    if backend not in {"hybrid", "openai"}:
        raise ValueError(f"unsupported METADATA_EXTRACTOR_BACKEND: {backend}")
    if not settings.openai_api_key:
        if backend == "hybrid":
            return local_extractor
        raise ValueError(
            "OPENAI_API_KEY is required when METADATA_EXTRACTOR_BACKEND=openai"
        )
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
            raise ValueError(
                "OPENAI_API_KEY is required when SEARCH_INTENT_RESOLVER_BACKEND=openai"
            )
        return OpenAISearchIntentResolver(
            api_key=settings.openai_api_key,
            model=settings.openai_intent_model,
            timeout_seconds=settings.openai_request_timeout_seconds,
            default_timezone=settings.openai_metadata_timezone,
            client=openai_client,
        )
    raise ValueError(f"unsupported SEARCH_INTENT_RESOLVER_BACKEND: {backend}")


def build_analysis_service(
    *,
    market_data: MarketDataRepository | None = None,
    candidate_search: CandidateSearchRepository | None = None,
    v2_candidate_search: CandidateSearchRepository | None = None,
    engine_runtimes: dict[str, SearchEngineRuntime] | None = None,
    market_symbol_repository: MarketSymbolRepository | None = None,
    ranking_service: RankingService | None = None,
    metadata_extractor: ChartMetadataExtractor | None = None,
    search_intent_resolver: SearchIntentResolver | None = None,
    image_shape_extractor: ImageShapeExtractor | None = None,
    image_validator: LocalChartImageValidator | None = None,
    db_min_coverage_ratio: float = 0.7,
    db_start_tolerance_intervals: int = 2,
) -> AnalysisService:
    """Assemble explicit overrides with local defaults; production calls use create_analysis_service."""
    market_data = market_data or InMemoryMarketDataRepository()
    candidate_search = candidate_search or InMemoryCandidateSearchRepository()
    resolved_metadata_extractor = metadata_extractor or ChartMetadataExtractor()
    resolved_intent_resolver = search_intent_resolver or HeuristicSearchIntentResolver()
    request_resolver = SearchRequestResolver(
        image_validator=image_validator or LocalChartImageValidator(),
        metadata_extractor=resolved_metadata_extractor,
        search_intent_resolver=resolved_intent_resolver,
        market_symbol_resolver=MarketSymbolResolver(
            market_symbol_repository or InMemoryMarketSymbolRepository()
        ),
    )
    resolved_ranking_service = ranking_service or RankingService()
    resolved_engine_runtimes = dict(engine_runtimes or {})
    resolved_engine_runtimes.setdefault(
        "v2",
        SearchEngineRuntime(
            v2_candidate_search
            or (
                InMemoryV2CandidateSearchRepository()
                if isinstance(candidate_search, InMemoryCandidateSearchRepository)
                else candidate_search
            ),
            RankingService(V2RankingStrategy()),
            result_selector=select_diverse_results,
            search_for_ranking=v2_candidate_search.search_for_ranking
            if isinstance(v2_candidate_search, PostgresV2CandidateSearchRepository)
            else None,
            history_search=v2_candidate_search.search_price_history
            if isinstance(v2_candidate_search, PostgresV2CandidateSearchRepository)
            else None,
            counterpart_search=v2_candidate_search.counterpart_windows
            if isinstance(v2_candidate_search, PostgresV2CandidateSearchRepository)
            else None,
        ),
    )
    search_execution = SearchExecutionService(
        candidate_search=candidate_search,
        ranking_service=resolved_ranking_service,
        engine_runtimes=resolved_engine_runtimes,
    )

    resolved_image_shape_extractor = image_shape_extractor or ImageShapeExtractor()
    query_preparation = QueryPreparationService(
        source_resolver=QuerySourceResolver(
            market_data=market_data,
            image_shape_extractor=resolved_image_shape_extractor,
            db_min_coverage_ratio=db_min_coverage_ratio,
            db_start_tolerance_intervals=db_start_tolerance_intervals,
        ),
        feature_assembler=QueryFeatureAssembler(),
    )
    response_mapper = SearchResponseMapper()

    return AnalysisService(
        request_resolver=request_resolver,
        query_preparation=query_preparation,
        search_execution=search_execution,
        response_mapper=response_mapper,
        checkpoint_builder=SearchCheckpointBuilder(),
        query_candle_loader=QueryCandleLoader(market_data),
        contract_validator=ProgressiveContractValidator(),
        request_policies={"v2": resolve_pipeline_defaults},
        development_adapters=isinstance(market_data, InMemoryMarketDataRepository)
        or isinstance(candidate_search, InMemoryCandidateSearchRepository),
    )
