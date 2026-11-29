from dataclasses import replace

from app.candle_features.models import WindowFeature
from app.market_data.models import Candle
from app.shared.enums import QuerySourceType
from app.similarity_search.models import CandidateSegment
from app.similarity_search.ranking_models import (
    RankedCandidate,
    RankingStrategy,
    RankingWeights,
)
from app.similarity_search.ranking_v1 import V1RankingStrategy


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
        scored = [
            self.strategy.score(
                query_candles, candidate, weights, query_source, query_feature
            )
            for candidate in candidates
        ]
        ordered = sorted(scored, key=self.strategy.sort_key)
        return [
            replace(result, rank=rank) for rank, result in enumerate(ordered, start=1)
        ]
