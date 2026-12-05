from dataclasses import dataclass
from typing import Protocol

from app.candle_features.models import WindowFeature
from app.market_data.models import Candle
from app.shared.enums import QuerySourceType
from app.similarity_search.models import CandidateSegment, RankingWeights


@dataclass(frozen=True)
class SimilarityScores:
    total: float
    price_shape: float
    candle_shape: float
    wick: float
    volume_pattern: float
    volatility: float


@dataclass(frozen=True)
class RankedCandidate:
    candidate: CandidateSegment
    rank: int
    distance: float
    score: float
    scores: SimilarityScores
    query_source: QuerySourceType


class RankingDataError(ValueError): pass  # fmt: skip # noqa: E701


class RankingStrategy(Protocol):
    def score(
        self,
        query_candles: list[Candle],
        candidate: CandidateSegment,
        weights: RankingWeights,
        query_source: QuerySourceType,
        query_feature: WindowFeature | None,
    ) -> RankedCandidate: ...

    def sort_key(
        self, result: RankedCandidate
    ) -> tuple[float, float] | tuple[float, float, str]: ...
