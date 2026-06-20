from statistics import pstdev

from app.domain.enums import QuerySourceType
from app.domain.models import CandidateSegment, Candle, WindowFeature
from app.features.candle_window import build_candle_window_feature
from app.schemas.analysis import ResultMetadata, ResultScores, ResultWindow, RerankWeights, SearchResult
from app.search.similarity import distance_to_similarity, l2_distance


class RankingService:
    def rerank(
        self,
        query_candles: list[Candle],
        candidates: list[CandidateSegment],
        weights: RerankWeights,
        query_source: QuerySourceType = QuerySourceType.DB_OHLCV,
        query_feature: WindowFeature | None = None,
    ) -> list[SearchResult]:
        effective_weights = _effective_weights(weights, query_source)
        scored = [
            self._score_candidate(
                query_candles,
                candidate,
                effective_weights,
                query_source,
                query_feature,
            )
            for candidate in candidates
        ]
        sorted_results = sorted(scored, key=lambda result: result.score, reverse=True)
        return [
            result.model_copy(update={"rank": rank})
            for rank, result in enumerate(sorted_results, start=1)
        ]

    def _score_candidate(
        self,
        query_candles: list[Candle],
        candidate: CandidateSegment,
        weights: RerankWeights,
        query_source: QuerySourceType,
        query_feature: WindowFeature | None,
    ) -> SearchResult:
        query_feature = query_feature or build_candle_window_feature(query_candles, window_size=candidate.window_size)
        candidate_feature = build_candle_window_feature(candidate.candles, window_size=candidate.window_size)

        price_shape = _component_similarity(query_feature.vector, candidate_feature.vector, 0)
        candle_shape = _component_similarity(query_feature.vector, candidate_feature.vector, 1)
        upper_wick = _component_similarity(query_feature.vector, candidate_feature.vector, 2)
        lower_wick = _component_similarity(query_feature.vector, candidate_feature.vector, 3)
        wick = (upper_wick + lower_wick) / 2
        volume_pattern = _series_similarity(
            [candle.volume for candle in query_candles],
            [candle.volume for candle in candidate.candles],
        ) if query_candles else 0.0
        volatility = (
            _scalar_similarity(
                _close_return_volatility(query_candles),
                _close_return_volatility(candidate.candles),
            )
            if query_candles
            else 0.0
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

        scores = ResultScores(
            total=round(_clamp(final_score, 0.0, 1.0), 6),
            price_shape=round(price_shape, 6),
            candle_shape=round(candle_shape, 6),
            wick=round(wick, 6),
            volume_pattern=round(volume_pattern, 6),
            volatility=round(volatility, 6),
        )

        return SearchResult(
            rank=1,
            symbol=candidate.symbol,
            interval=candidate.interval,
            start_time=candidate.start_time,
            end_time=candidate.end_time,
            window=ResultWindow(
                search_profile=candidate.search_profile,
                window_size=candidate.window_size,
            ),
            distance=round(candidate.vector_distance, 6),
            score=scores.total,
            scores=scores,
            metadata=ResultMetadata(
                market_type=candidate.market_type,
                price_change_pct=candidate.price_change_pct,
                volatility=candidate.volatility,
                avg_quote_volume=candidate.avg_quote_volume,
                max_quote_volume=candidate.max_quote_volume,
                total_quote_volume=candidate.total_quote_volume,
                volume_spike_ratio=candidate.volume_spike_ratio,
                volume_trend_slope=candidate.volume_trend_slope,
            ),
            chart_data_ref=_chart_data_ref(candidate),
            explanation=_explanation(query_source),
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


def _effective_weights(weights: RerankWeights, query_source: QuerySourceType) -> RerankWeights:
    if query_source == QuerySourceType.DB_OHLCV:
        return weights
    return RerankWeights(
        price_shape=max(weights.price_shape, 0.45),
        candle_shape=max(weights.candle_shape, 0.35),
        wick=max(weights.wick, 0.2),
        volume_pattern=0.0,
        volatility=0.0,
    )


def _explanation(query_source: QuerySourceType) -> str:
    if query_source == QuerySourceType.DB_OHLCV_WITH_IMAGE_TAIL:
        return "Fixed-window price shape and candle structure were reranked with recent missing tail candles patched from image structure; volume and volatility weights were disabled."
    if query_source == QuerySourceType.IMAGE_EXTRACTED:
        return "Fixed-window price shape and candle structure were reranked with image-extracted volume and volatility weights disabled."
    return "Fixed-window price shape and candle structure were reranked from source OHLCV."


def _chart_data_ref(candidate: CandidateSegment) -> str:
    return (
        f"ohlcv:{candidate.symbol}:{candidate.interval.value}:"
        f"{candidate.start_time.isoformat()}:{candidate.end_time.isoformat()}"
    )
