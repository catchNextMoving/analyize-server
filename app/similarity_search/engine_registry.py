from collections.abc import Callable, Mapping
from dataclasses import dataclass

from app.candle_features.models import WindowFeature
from app.shared.enums import CandleInterval
from app.similarity_search.bounded_ranking import BoundedWindowPool
from app.similarity_search.diversity import select_diverse_results
from app.similarity_search.models import (
    CandidateSegment,
    PartialHistoryCandidates,
    SearchOptions,
)
from app.similarity_search.ports import CandidateSearchRepository
from app.similarity_search.ranking import RankingService
from app.similarity_search.ranking_models import RankedCandidate
from app.similarity_search.ranking_v2 import V2RankingStrategy

ResultSelector = Callable[[list[RankedCandidate], int], list[RankedCandidate]]


def _ranked_prefix(results: list[RankedCandidate], limit: int) -> list[RankedCandidate]:
    return results[:limit]


@dataclass(frozen=True)
class SearchEngineRuntime:
    candidate_search: CandidateSearchRepository
    ranking_service: RankingService
    result_selector: ResultSelector = _ranked_prefix
    counterpart_search: (
        Callable[
            [list[CandidateSegment], WindowFeature, SearchOptions],
            list[CandidateSegment],
        ]
        | None
    ) = None
    search_for_ranking: (
        Callable[
            [WindowFeature, CandleInterval, SearchOptions, tuple[float, float]],
            list[CandidateSegment] | BoundedWindowPool,
        ]
        | None
    ) = None

    history_search: (
        Callable[
            [
                WindowFeature,
                CandleInterval,
                SearchOptions,
                tuple[float, float],
                Callable[[CandidateSegment], RankedCandidate],
                float,
            ],
            list[RankedCandidate] | PartialHistoryCandidates | None,
        ]
        | None
    ) = None

    def supports_score_bounds(self):
        return (
            type(self.ranking_service.strategy) is V2RankingStrategy
            and self.result_selector is select_diverse_results
        )

    def search(self, query_feature, interval, options):
        strategy = self.ranking_service.strategy
        # Projected score bounds and overlap suppression certify this scorer
        # and selector only. Custom engines keep their own candidate ordering.
        if self.search_for_ranking is not None and self.supports_score_bounds():
            alignment = (strategy.dtw_band_fraction, strategy.dtw_warp_penalty)
            return self.search_for_ranking(query_feature, interval, options, alignment)
        return self.candidate_search.search(
            query_feature=query_feature, interval=interval, options=options
        )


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


class SearchEngineNotRegisteredError(ValueError):
    def __init__(self, engine_id: str) -> None:
        super().__init__(f"search engine is not registered: {engine_id}")
        self.engine_id = engine_id


__all__ = [
    "SearchEngineNotRegisteredError",
    "SearchEngineRegistry",
    "SearchEngineRuntime",
]
