from dataclasses import dataclass
from math import isfinite
from typing import Protocol

from app.candle_features.models import WindowFeature
from app.market_data.models import Candle
from app.shared.enums import QuerySourceType
from app.similarity_search.models import CandidateSegment


@dataclass(frozen=True)
class RankingWeights:
    price_shape: float = 0.3
    candle_shape: float = 0.3
    wick: float = 0.2
    volume_pattern: float = 0.15
    volatility: float = 0.05

    def __post_init__(self) -> None:
        values = (
            self.price_shape,
            self.candle_shape,
            self.wick,
            self.volume_pattern,
            self.volatility,
        )
        if any(not isfinite(value) or value < 0 for value in values):
            raise ValueError("rerank weights must be finite and non-negative")
        if not any(value > 0 for value in values):
            raise ValueError("at least one rerank weight must be greater than zero")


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
