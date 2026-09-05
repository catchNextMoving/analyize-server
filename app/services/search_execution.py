from collections.abc import Callable
from dataclasses import dataclass, field

from app.core.monitoring import current_monitoring, measure_stage
from app.domain.enums import (
    CandleInterval,
    QuerySourceType,
    SearchStatus,
    WarningCode,
)
from app.domain.models import Candle, SearchOptions, WindowFeature
from app.external_io import RepositoryError
from app.schemas.analysis import RerankWeights, SearchResult, WarningMessage
from app.search.candidates import (
    CandidateSearchRepository,
    FeatureTableNotFoundError,
)
from app.services.ranking_service import RankingDataError, RankingService


@dataclass(frozen=True)
class SearchExecutionResult:
    status: SearchStatus
    results: list[SearchResult] = field(default_factory=list)
    warnings: list[WarningMessage] = field(default_factory=list)


class SearchExecutionService:
    """Runs the candidate-search and reranking stages for every API flow."""

    def __init__(
        self,
        candidate_search: CandidateSearchRepository,
        ranking_service: RankingService,
    ) -> None:
        self.candidate_search = candidate_search
        self.ranking_service = ranking_service

    def execute(
        self,
        *,
        query_feature: WindowFeature,
        query_candle_loader: Callable[[], list[Candle]],
        interval: CandleInterval,
        options: SearchOptions,
        rerank_weights: RerankWeights,
        query_source: QuerySourceType,
    ) -> SearchExecutionResult:
        try:
            with measure_stage("candidate_search"):
                candidates = self.candidate_search.search(
                    query_feature=query_feature,
                    interval=interval,
                    options=options,
                )
        except FeatureTableNotFoundError:
            return SearchExecutionResult(
                status=SearchStatus.NOT_FOUND,
                warnings=[
                    WarningMessage(
                        code=WarningCode.FEATURE_TABLE_NOT_FOUND,
                        message="fixed_window feature table is not available yet",
                    )
                ],
            )
        except RepositoryError:
            return SearchExecutionResult(
                status=SearchStatus.FAILED,
                warnings=[WarningMessage(code=WarningCode.CANDIDATE_SEARCH_FAILED)],
            )

        monitoring = current_monitoring()
        if monitoring is not None:
            monitoring.candidates.observe(len(candidates))
        if not candidates:
            return SearchExecutionResult(
                status=SearchStatus.NOT_FOUND,
                warnings=[
                    WarningMessage(
                        code=WarningCode.LOW_CANDIDATE_COUNT,
                        message="primary candidate search returned no results",
                    )
                ],
            )

        try:
            with measure_stage("query_candle_load"):
                query_candles = query_candle_loader()
        except RepositoryError:
            return SearchExecutionResult(
                status=SearchStatus.FAILED,
                warnings=[WarningMessage(code=WarningCode.MARKET_DATA_LOOKUP_FAILED)],
            )

        try:
            with measure_stage("reranking"):
                ranked_results = self.ranking_service.rerank(
                    query_candles=query_candles,
                    candidates=candidates,
                    weights=rerank_weights,
                    query_source=query_source,
                    query_feature=query_feature,
                )
        except RankingDataError:
            return SearchExecutionResult(
                status=SearchStatus.FAILED,
                warnings=[WarningMessage(code=WarningCode.RANKING_FAILED)],
            )

        return SearchExecutionResult(
            status=SearchStatus.OK,
            results=ranked_results[: options.top_k],
        )
