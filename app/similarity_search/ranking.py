from dataclasses import replace

from app.candle_features.models import WindowFeature
from app.core.deadline import remaining_timeout_seconds
from app.market_data.models import Candle
from app.shared.enums import QuerySourceType
from app.similarity_search.diversity import select_diverse_results
from app.similarity_search.models import CandidateSegment
from app.similarity_search.ranking_models import (
    RankedCandidate,
    RankingStrategy,
    RankingWeights,
)
from app.similarity_search.ranking_v1 import V1RankingStrategy
from app.similarity_search.retrieval_policy import remaining_starts


class RankingService:
    def __init__(self, strategy: RankingStrategy | None = None) -> None:
        self.strategy = strategy or V1RankingStrategy()

    def rerank(
        self,
        query_candles: list[Candle],
        candidates: list[CandidateSegment],
        weights: RankingWeights,
        query_source: QuerySourceType = QuerySourceType.DB_OHLCV,
        query_feature: WindowFeature | None = None,
    ) -> list[RankedCandidate]:
        def score(candidate: CandidateSegment) -> RankedCandidate:
            remaining_timeout_seconds(1.0)
            return self.strategy.score(
                query_candles, candidate, weights, query_source, query_feature
            )

        scored = [score(candidate) for candidate in candidates]
        neighborhoods = [r for r in scored if r.candidate.neighborhood is not None]
        if neighborhoods and query_feature is not None:
            limit = neighborhoods[0].candidate.neighborhood.options.top_k
            leaders = sorted(neighborhoods, key=self.strategy.sort_key)[: 2 * limit]
            leaders.extend(select_diverse_results(neighborhoods, 2 * limit))
            seen = {
                (c.listing.listing_id, c.interval, c.window_size, c.start_time)
                for c in candidates
            }
            # One leader may appear in both lists. Each shifted window is scored once.
            for leader in {r.candidate.candidate_id: r for r in leaders}.values():
                scored.extend(
                    score(candidate)
                    for candidate in remaining_starts(
                        leader.candidate, query_feature, seen
                    )
                )
        ordered = sorted(scored, key=self.strategy.sort_key)
        return [
            replace(result, rank=rank) for rank, result in enumerate(ordered, start=1)
        ]
