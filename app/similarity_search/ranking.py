from dataclasses import replace
from math import log
from statistics import mean, pstdev

from app.market_data.models import Candle
from app.patterns.encoding import build_candle_window_feature, resample_series
from app.patterns.models import PER_CANDLE_FEATURE_COUNT, WindowFeature
from app.shared.enums import QuerySourceType
from app.shared.numeric import clamp, linear_slope
from app.similarity_search.models import CandidateSegment
from app.similarity_search.ranking_models import (
    RankedCandidate,
    RankingWeights,
    SimilarityScores,
)
from app.similarity_search.scoring_v2 import score_components, validate_alignment_policy
from app.similarity_search.similarity import distance_to_similarity, l2_distance


class RankingDataError(ValueError):
    pass


class RankingService:
    def __init__(
        self,
        pipeline_version: str = "v1",
        *,
        dtw_band_fraction: float = 0.1,
        dtw_warp_penalty: float = 0.05,
    ) -> None:
        if pipeline_version not in {"v1", "v2"}:
            raise ValueError("pipeline_version must be v1 or v2")
        validate_alignment_policy(dtw_band_fraction, dtw_warp_penalty)
        self.pipeline_version = pipeline_version
        self.dtw_band_fraction = dtw_band_fraction
        self.dtw_warp_penalty = dtw_warp_penalty

    def rerank(
        self,
        query_candles: list[Candle],
        candidates: list[CandidateSegment],
        weights: RankingWeights,
        query_source: QuerySourceType = QuerySourceType.DB_OHLCV,
        query_feature: WindowFeature | None = None,
    ) -> list[RankedCandidate]:
        pipeline_version = getattr(self, "pipeline_version", "v1")
        effective_weights = (
            _effective_weights(weights, query_source)
            if pipeline_version == "v1"
            else weights
        )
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
        sorted_results = sorted(
            scored,
            key=lambda result: (
                -result.score,
                result.distance,
                *((result.candidate.candidate_id,) if pipeline_version == "v2" else ()),
            ),
        )
        return [
            replace(result, rank=rank)
            for rank, result in enumerate(sorted_results, start=1)
        ]

    def _score_candidate(
        self,
        query_candles: list[Candle],
        candidate: CandidateSegment,
        weights: RankingWeights,
        query_source: QuerySourceType,
        query_feature: WindowFeature | None,
    ) -> RankedCandidate:
        query_feature = query_feature or build_candle_window_feature(
            query_candles, window_size=candidate.window_size
        )
        is_v2 = getattr(self, "pipeline_version", "v1") == "v2"
        candidate_feature = (
            candidate.persisted_feature
            if is_v2 and candidate.persisted_feature is not None
            else build_candle_window_feature(
                candidate.candles, window_size=candidate.window_size
            )
        )
        if is_v2:
            if query_feature.feature_version != candidate_feature.feature_version:
                raise RankingDataError(
                    "query and candidate feature versions must match"
                )
            components, active = score_components(
                query_feature,
                candidate_feature,
                query_candles,
                candidate.candles,
                query_source,
                band_fraction=getattr(self, "dtw_band_fraction", 0.1),
                warp_penalty=getattr(self, "dtw_warp_penalty", 0.05),
            )
            total_weight = sum(getattr(weights, name) for name in active)
            final_score = (
                sum(components[name] * getattr(weights, name) for name in active)
                / total_weight
                if total_weight
                else 0.0
            )
            scores = SimilarityScores(
                total=round(clamp(final_score, 0.0, 1.0), 6),
                **{name: round(value, 6) for name, value in components.items()},
            )
            return RankedCandidate(
                candidate=candidate,
                rank=1,
                distance=round(1.0 - final_score, 9),
                score=scores.total,
                scores=scores,
                query_source=query_source,
            )
        _validate_feature_pair(query_feature, candidate_feature)

        price_shape = _price_shape_similarity(query_feature, candidate_feature)
        candle_shape = _candle_shape_similarity(query_feature, candidate_feature)
        wick = _wick_similarity(query_feature, candidate_feature)
        volume_pattern = (
            _volume_pattern_similarity(query_candles, candidate.candles)
            if query_candles
            else 0.0
        )
        volatility = (
            _volatility_similarity(query_candles, candidate.candles)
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

        scores = SimilarityScores(
            total=round(clamp(final_score, 0.0, 1.0), 6),
            price_shape=round(price_shape, 6),
            candle_shape=round(candle_shape, 6),
            wick=round(wick, 6),
            volume_pattern=round(volume_pattern, 6),
            volatility=round(volatility, 6),
        )

        return RankedCandidate(
            candidate=candidate,
            rank=1,
            distance=round(candidate.vector_distance, 6),
            score=scores.total,
            scores=scores,
            query_source=query_source,
        )


def _validate_feature_pair(
    query_feature: WindowFeature,
    candidate_feature: WindowFeature,
) -> None:
    if query_feature.feature_version != candidate_feature.feature_version:
        raise RankingDataError("query and candidate feature versions must match")
    if query_feature.window_size != candidate_feature.window_size:
        raise RankingDataError("query and candidate window sizes must match")
    if query_feature.dimension != candidate_feature.dimension:
        raise RankingDataError("query and candidate feature dimensions must match")


def _price_shape_similarity(
    query_feature: WindowFeature, candidate_feature: WindowFeature
) -> float:
    query_levels = _component(query_feature, 0)
    candidate_levels = _component(candidate_feature, 0)
    return _weighted_average(
        [
            (_series_similarity(query_levels, candidate_levels), 0.45),
            (
                _series_similarity(_deltas(query_levels), _deltas(candidate_levels)),
                0.35,
            ),
            (
                _direction_agreement(_deltas(query_levels), _deltas(candidate_levels)),
                0.20,
            ),
        ]
    )


def _candle_shape_similarity(
    query_feature: WindowFeature, candidate_feature: WindowFeature
) -> float:
    query_bodies = _component(query_feature, 1)
    candidate_bodies = _component(candidate_feature, 1)
    return _weighted_average(
        [
            (_series_similarity(query_bodies, candidate_bodies), 0.45),
            (
                _series_similarity(
                    [abs(value) for value in query_bodies],
                    [abs(value) for value in candidate_bodies],
                ),
                0.35,
            ),
            (_direction_agreement(query_bodies, candidate_bodies), 0.20),
        ]
    )


def _wick_similarity(
    query_feature: WindowFeature, candidate_feature: WindowFeature
) -> float:
    query_upper = _component(query_feature, 2)
    candidate_upper = _component(candidate_feature, 2)
    query_lower = _component(query_feature, 3)
    candidate_lower = _component(candidate_feature, 3)
    query_balance = [
        upper - lower for upper, lower in zip(query_upper, query_lower, strict=True)
    ]
    candidate_balance = [
        upper - lower
        for upper, lower in zip(candidate_upper, candidate_lower, strict=True)
    ]
    return _weighted_average(
        [
            (_series_similarity(query_upper, candidate_upper), 0.30),
            (_series_similarity(query_lower, candidate_lower), 0.30),
            (_series_similarity(query_balance, candidate_balance), 0.25),
            (_direction_agreement(query_balance, candidate_balance), 0.15),
        ]
    )


def _component(feature: WindowFeature, offset: int) -> list[float]:
    return feature.vector[offset::PER_CANDLE_FEATURE_COUNT]


def _series_similarity(left: list[float], right: list[float]) -> float:
    if len(left) != len(right):
        raise RankingDataError("series lengths must match before similarity scoring")
    left_normalized = _normalize(left)
    right_normalized = _normalize(right)
    if not left_normalized:
        return 0.0
    return distance_to_similarity(l2_distance(left_normalized, right_normalized))


def _scalar_similarity(left: float, right: float) -> float:
    scale = max(abs(left), abs(right), 1e-9)
    return 1.0 / (1.0 + abs(left - right) / scale)


def _volume_pattern_similarity(
    query_candles: list[Candle],
    candidate_candles: list[Candle],
) -> float:
    query_quote_volumes = _quote_volume_series(query_candles)
    candidate_quote_volumes = _quote_volume_series(candidate_candles)
    if query_quote_volumes is None or candidate_quote_volumes is None:
        return 0.0
    query_volumes = _safe_log_series(
        resample_series(query_quote_volumes, len(candidate_quote_volumes))
    )
    candidate_volumes = _safe_log_series(candidate_quote_volumes)
    return _weighted_average(
        [
            (_series_similarity(query_volumes, candidate_volumes), 0.45),
            (
                _series_similarity(_deltas(query_volumes), _deltas(candidate_volumes)),
                0.25,
            ),
            (
                _scalar_similarity(
                    _spike_ratio(query_volumes), _spike_ratio(candidate_volumes)
                ),
                0.20,
            ),
            (
                _scalar_similarity(
                    linear_slope(query_volumes),
                    linear_slope(candidate_volumes),
                ),
                0.10,
            ),
        ]
    )


def _volatility_similarity(
    query_candles: list[Candle], candidate_candles: list[Candle]
) -> float:
    query_returns = _close_returns(query_candles)
    candidate_returns = _close_returns(candidate_candles)
    if not query_returns or not candidate_returns:
        return 0.0
    query_returns = resample_series(query_returns, len(candidate_returns))
    return _weighted_average(
        [
            (
                _scalar_similarity(
                    _series_std(query_returns), _series_std(candidate_returns)
                ),
                0.45,
            ),
            (
                _series_similarity(
                    [abs(value) for value in query_returns],
                    [abs(value) for value in candidate_returns],
                ),
                0.30,
            ),
            (
                _scalar_similarity(
                    _range_volatility(query_candles),
                    _range_volatility(candidate_candles),
                ),
                0.25,
            ),
        ]
    )


def _close_returns(candles: list[Candle]) -> list[float]:
    returns = []
    for previous, current in zip(candles, candles[1:], strict=False):
        if previous.close > 0:
            returns.append((current.close - previous.close) / previous.close)
    return returns


def _range_volatility(candles: list[Candle]) -> float:
    ranges = [
        (candle.high - candle.low) / candle.close
        for candle in candles
        if candle.close > 0 and candle.high >= candle.low
    ]
    return _series_std(ranges)


def _series_std(values: list[float]) -> float:
    return pstdev(values) if len(values) > 1 else 0.0


def _normalize(values: list[float]) -> list[float]:
    if not values:
        return []
    min_value = min(values)
    max_value = max(values)
    if max_value == min_value:
        return [0.5 for _ in values]
    return [(value - min_value) / (max_value - min_value) for value in values]


def _deltas(values: list[float]) -> list[float]:
    return [
        current - previous
        for previous, current in zip(values, values[1:], strict=False)
    ]


def _direction_agreement(left: list[float], right: list[float]) -> float:
    if len(left) != len(right):
        raise RankingDataError("series lengths must match before direction scoring")
    if not left:
        return 0.0
    matches = 0
    for left_value, right_value in zip(left, right, strict=True):
        if _sign(left_value) == _sign(right_value):
            matches += 1
    return matches / len(left)


def _sign(value: float) -> int:
    if value > 1e-9:
        return 1
    if value < -1e-9:
        return -1
    return 0


def _quote_volume_series(candles: list[Candle]) -> list[float] | None:
    if not candles or any(candle.quote_volume is None for candle in candles):
        return None
    return [
        float(candle.quote_volume)
        for candle in candles
        if candle.quote_volume is not None
    ]


def _safe_log_series(values: list[float]) -> list[float]:
    return [log(max(value, 0.0) + 1.0) for value in values]


def _spike_ratio(values: list[float]) -> float:
    if not values:
        return 0.0
    baseline = mean(values)
    if baseline <= 0:
        return 0.0
    return max(values) / baseline


def _weighted_average(items: list[tuple[float, float]]) -> float:
    weighted_sum = sum(clamp(value, 0.0, 1.0) * weight for value, weight in items)
    total_weight = sum(weight for _value, weight in items)
    return weighted_sum / total_weight if total_weight else 0.0


def _effective_weights(
    weights: RankingWeights, query_source: QuerySourceType
) -> RankingWeights:
    if query_source == QuerySourceType.DB_OHLCV:
        return weights
    return RankingWeights(
        price_shape=max(weights.price_shape, 0.45),
        candle_shape=max(weights.candle_shape, 0.35),
        wick=max(weights.wick, 0.2),
        volume_pattern=0.0,
        volatility=0.0,
    )
