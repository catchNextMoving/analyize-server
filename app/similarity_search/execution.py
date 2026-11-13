import logging
from collections.abc import Callable
from dataclasses import dataclass, field

from app.contracts.search import AnalysisSearchRequest, WarningMessage
from app.core.deadline import current_request_id
from app.core.monitoring import current_monitoring, measure_stage
from app.market_data.models import Candle
from app.patterns.models import WindowFeature
from app.shared.enums import CandleInterval, QuerySourceType, SearchStatus, WarningCode
from app.shared.external_io import (
    RepositoryError,
    RepositoryInvalidResponse,
    RepositoryTimeout,
    RepositoryUnavailable,
)
from app.similarity_search.engine_registry import (
    SearchEngineNotRegisteredError,
    SearchEngineRegistry,
    SearchEngineRuntime,
)
from app.similarity_search.models import SearchOptions
from app.similarity_search.ports import (
    CandidateSearchRepository,
    FeatureTableNotFoundError,
    SearchIndexNotReadyError,
)
from app.similarity_search.ranking import RankingDataError, RankingService
from app.similarity_search.ranking_models import RankedCandidate, RankingWeights

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SearchExecutionResult:
    status: SearchStatus
    results: list[RankedCandidate] = field(default_factory=list)
    warnings: list[WarningMessage] = field(default_factory=list)
    failure_reason: str | None = None


class SearchExecutionService:
    """Runs the candidate-search and reranking stages for every API flow."""

    def __init__(
        self,
        candidate_search: CandidateSearchRepository,
        ranking_service: RankingService,
        engine_runtimes: dict[str, SearchEngineRuntime] | None = None,
    ) -> None:
        self.registry = SearchEngineRegistry(
            {
                "v1": SearchEngineRuntime(candidate_search, ranking_service),
                **(engine_runtimes or {}),
            }
        )

    def prepare_request(self, request: AnalysisSearchRequest) -> AnalysisSearchRequest:
        return self.registry.prepare_request(request)

    def execute(
        self,
        *,
        query_feature: WindowFeature,
        query_candle_loader: Callable[[], list[Candle]],
        interval: CandleInterval,
        options: SearchOptions,
        rerank_weights: RankingWeights,
        query_source: QuerySourceType,
        pipeline_version: str = "v1",
    ) -> SearchExecutionResult:
        try: runtime = self.registry.require(pipeline_version)  # fmt: skip # noqa: E701
        except SearchEngineNotRegisteredError as exc:
            return SearchExecutionResult(
                status=SearchStatus.INVALID_REQUEST,
                warnings=[
                    WarningMessage(
                        code=WarningCode.INVALID_SEARCH_OPTION, message=str(exc)
                    )
                ],
            )
        candidate_search = runtime.candidate_search
        ranking_service = runtime.ranking_service
        try:
            with measure_stage("candidate_search"):
                candidates = candidate_search.search(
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
        except SearchIndexNotReadyError:
            return SearchExecutionResult(
                status=SearchStatus.FAILED,
                warnings=[
                    WarningMessage(
                        code=WarningCode.CANDIDATE_SEARCH_FAILED,
                        message="The search index is not ready for this pipeline version.",
                    )
                ],
            )
        except RepositoryError as exc:
            reason = None
            if isinstance(exc, RepositoryTimeout): reason = "repository_timeout"  # fmt: skip # noqa: E701
            elif isinstance(exc, RepositoryUnavailable): reason = "repository_unavailable"  # fmt: skip # noqa: E701
            elif isinstance(exc, RepositoryInvalidResponse): reason = "repository_invalid_response"  # fmt: skip # noqa: E701
            logger.warning(
                "candidate repository failed",
                extra={
                    "request_id": current_request_id(),
                    "failure_stage": "candidate_search",
                    "failure_reason": reason,
                    "error_type": type(exc).__name__,
                },
            )
            return SearchExecutionResult(
                status=SearchStatus.FAILED,
                failure_reason=reason,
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
                ranked_results = ranking_service.rerank(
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
            results=runtime.result_selector(ranked_results, options.top_k),
        )
