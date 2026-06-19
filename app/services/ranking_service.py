from statistics import pstdev

from app.domain.models import CandidateSegment, Candle
from app.features.candle_window import build_candle_window_feature
from app.schemas.analysis import CandidateResult, RerankWeights
from app.search.similarity import distance_to_similarity, l2_distance


class RankingService:
    def rerank(
        self,
        query_candles: list[Candle],
        candidates: list[CandidateSegment],
        weights: RerankWeights,
    ) -> list[CandidateResult]:
        scored = [
            self._score_candidate(query_candles, candidate, weights)
            for candidate in candidates
        ]
        return sorted(scored, key=lambda result: result.similarity_score, reverse=True)

    def _score_candidate(
        self,
        query_candles: list[Candle],
        candidate: CandidateSegment,
        weights: RerankWeights,
    ) -> CandidateResult:
        query_feature = build_candle_window_feature(query_candles, window_size=candidate.window_size)
        candidate_feature = build_candle_window_feature(candidate.candles, window_size=candidate.window_size)

        price_shape = _component_similarity(query_feature.vector, candidate_feature.vector, 0)
        candle_shape = _component_similarity(query_feature.vector, candidate_feature.vector, 1)
        upper_wick = _component_similarity(query_feature.vector, candidate_feature.vector, 2)
        lower_wick = _component_similarity(query_feature.vector, candidate_feature.vector, 3)
        wick = (upper_wick + lower_wick) / 2
        volume_pattern = _series_similarity(
            [candle.volume for candle in query_candles],
            [candle.volume for candle in candidate.candles],
        )
        volatility = _scalar_similarity(
            _close_return_volatility(query_candles),
            _close_return_volatility(candidate.candles),
        )

        weighted_sum = (
            price_shape * weights.price_shape
            + candle_shape * weights.candle_shape
            + wick * weights.wick
            + volume_pattern * weights.volume_pattern
            + volatility * weights.volatility
        )
        total_weight = (
            weights.price_shape
            + weights.candle_shape
            + weights.wick
            + weights.volume_pattern
            + weights.volatility
        )
        final_score = weighted_sum / total_weight if total_weight else 0.0

        return CandidateResult(
            candidate_id=candidate.candidate_id,
            symbol=candidate.symbol,
            interval=candidate.interval,
            window_size=candidate.window_size,
            start_time=candidate.start_time,
            end_time=candidate.end_time,
            vector_distance=candidate.vector_distance,
            similarity_score=round(_clamp(final_score, 0.0, 1.0), 6),
            ranking_explanation={
                "price_shape": round(price_shape, 6),
                "candle_shape": round(candle_shape, 6),
                "wick": round(wick, 6),
                "volume_pattern": round(volume_pattern, 6),
                "volatility": round(volatility, 6),
            },
        )


def _component_similarity(left: list[float], right: list[float], offset: int) -> float:
    left_component = left[offset::4]
    right_component = right[offset::4]
    return distance_to_similarity(l2_distance(left_component, right_component))


def _series_similarity(left: list[float], right: list[float]) -> float:
    left_normalized = _normalize(left)
    right_normalized = _normalize(right)
    target_length = min(len(left_normalized), len(right_normalized))
    if target_length == 0:
        return 0.0
    return distance_to_similarity(
        l2_distance(left_normalized[:target_length], right_normalized[:target_length])
    )


def _scalar_similarity(left: float, right: float) -> float:
    return 1.0 / (1.0 + abs(left - right))


def _close_return_volatility(candles: list[Candle]) -> float:
    returns = []
    for previous, current in zip(candles, candles[1:]):
        if previous.close > 0:
            returns.append((current.close - previous.close) / previous.close)
    return pstdev(returns) if len(returns) > 1 else 0.0


def _normalize(values: list[float]) -> list[float]:
    if not values:
        return []
    min_value = min(values)
    max_value = max(values)
    if max_value == min_value:
        return [0.5 for _ in values]
    return [(value - min_value) / (max_value - min_value) for value in values]


def _clamp(value: float, lower: float, upper: float) -> float:
    return max(lower, min(upper, value))
