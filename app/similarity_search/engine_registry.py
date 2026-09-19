from collections.abc import Callable, Mapping
from dataclasses import dataclass

from app.contracts.search import AnalysisSearchRequest
from app.similarity_search.ports import CandidateSearchRepository
from app.similarity_search.ranking import RankingService
from app.similarity_search.ranking_models import RankedCandidate

RequestPolicy = Callable[[AnalysisSearchRequest], AnalysisSearchRequest]
ResultSelector = Callable[[list[RankedCandidate], int], list[RankedCandidate]]


def _identity_policy(request: AnalysisSearchRequest) -> AnalysisSearchRequest:
    return request


def _ranked_prefix(results: list[RankedCandidate], limit: int) -> list[RankedCandidate]:
    return results[:limit]


@dataclass(frozen=True)
class SearchEngineRuntime:
    candidate_search: CandidateSearchRepository
    ranking_service: RankingService
    request_policy: RequestPolicy = _identity_policy
    result_selector: ResultSelector = _ranked_prefix


class SearchEngineRegistry:
    def __init__(
        self,
        runtimes: Mapping[str, SearchEngineRuntime],
        *,
        default_engine_id: str = "v1",
    ) -> None:
        self._runtimes = dict(runtimes)
        self.default_engine_id = default_engine_id
        if default_engine_id not in self._runtimes:
            raise ValueError("default search engine runtime must be registered")

    def require(self, engine_id: str) -> SearchEngineRuntime:
        try:
            return self._runtimes[engine_id]
        except KeyError as exception:
            raise SearchEngineNotRegisteredError(engine_id) from exception

    def prepare_request(self, request: AnalysisSearchRequest) -> AnalysisSearchRequest:
        return self.require(request.search_pipeline_version).request_policy(request)


class SearchEngineNotRegisteredError(ValueError):
    def __init__(self, engine_id: str) -> None:
        super().__init__(f"search engine is not registered: {engine_id}")
        self.engine_id = engine_id


__all__ = [
    "SearchEngineNotRegisteredError",
    "SearchEngineRegistry",
    "SearchEngineRuntime",
]
