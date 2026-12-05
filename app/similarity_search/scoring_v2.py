"""Price-shape-first V2 scoring over the existing four-channel feature."""

from collections.abc import Callable, Sequence
from math import ceil, dist, floor, isfinite, log, log1p, sqrt
from statistics import pstdev

from app.candle_features.encoding import normalize_price_levels, resample_series
from app.candle_features.models import PER_CANDLE_FEATURE_COUNT, WindowFeature
from app.market_data.models import Candle
from app.shared.enums import QuerySourceType
from app.similarity_search.image_price_shape import (
    TRACE_SHARE,
    TURN_SHARE,
    landmark_error,
    landmarks,
    measured_profile_error,
    price_profile,
)
from app.similarity_search.observed_prices import ObservedPricePattern
from app.similarity_search.turnover import (
    active_price_error,
    cumulative_turnover,
    turnover_penalty,
)

DIRECTION_POINTS = 12


def validate_alignment_policy(band_fraction: float, warp_penalty: float) -> None:
    if not isfinite(band_fraction) or not 0 <= band_fraction <= 0.25:
        raise ValueError("dtw_band_fraction must be finite and between 0 and 0.25")
    if not isfinite(warp_penalty) or warp_penalty <= 0:
        raise ValueError("dtw_warp_penalty must be finite and positive")


def rms_distance(left: Sequence[float], right: Sequence[float]) -> float:
    if not left or len(left) != len(right):
        raise ValueError("non-empty series of equal lengths are required")
    return sqrt(sum((a - b) ** 2 for a, b in zip(left, right, strict=True)) / len(left))


def bounded_dtw_distance(
    left: Sequence[float],
    right: Sequence[float],
    *,
    band_fraction: float = 0.1,
    warp_penalty: float = 0.05,
) -> float:
    """Compare native-length series within a scaled, endpoint-anchored band.

    The longer series supplies rows, so swapping inputs cannot change the band.
    Half a column allows discrete steps along the scaled diagonal for unequal
    lengths, even with zero optional warping. Additional horizontal/vertical
    moves pay a penalty; the unavoidable length difference is not penalized.
    """

    validate_alignment_policy(band_fraction, warp_penalty)
    _validate_series(left)
    _validate_series(right)
    if len(left) < len(right):
        left, right = right, left
    rows, columns = len(left), len(right)
    radius = max(0.5, floor((columns - 1) * band_fraction))
    previous = [float("inf")] * (columns + 1)
    previous[0] = 0.0
    for index, left_value in enumerate(left, start=1):
        current = [float("inf")] * (columns + 1)
        center = (index - 1) * (columns - 1) / max(1, rows - 1)
        for right_index in range(
            max(1, ceil(center - radius) + 1),
            min(columns, floor(center + radius) + 1) + 1,
        ):
            current[right_index] = (left_value - right[right_index - 1]) ** 2 + min(
                previous[right_index - 1],
                previous[right_index] + warp_penalty,
                current[right_index - 1] + warp_penalty,
            )
        previous = current
    excess_cost = previous[columns] - (rows - columns) * warp_penalty
    return sqrt(max(0.0, excess_cost) / rows)


def price_shape_similarity(
    left: Sequence[float],
    right: Sequence[float],
    *,
    chart_distance: float | None = None,
    band_fraction: float = 0.1,
    warp_penalty: float = 0.05,
) -> float:
    elastic = bounded_dtw_distance(
        left,
        right,
        band_fraction=band_fraction,
        warp_penalty=warp_penalty,
    )
    left_samples, right_samples = _aligned_series(left, right)
    coarse_left = resample_series(list(left), DIRECTION_POINTS)
    coarse_right = resample_series(list(right), DIRECTION_POINTS)
    # A nearly flat segment can change sign with one pixel of noise. Compare
    # signed displacements on the common normalized price scale instead.
    direction_error = sum(
        min(1.0, abs((right_value - left_value) - (other_right - other_left)))
        for left_value, right_value, other_left, other_right in zip(
            coarse_left,
            coarse_left[1:],
            coarse_right,
            coarse_right[1:],
            strict=False,
        )
    ) / (DIRECTION_POINTS - 1)
    close_score = max(0.0, 1.0 - rms_distance(left_samples, right_samples))
    chart_score = (
        close_score if chart_distance is None else max(0.0, 1.0 - chart_distance)
    )
    return (
        0.2 * max(0.0, 1.0 - elastic)
        + 0.10 * close_score
        + 0.60 * chart_score
        + 0.1 * (1.0 - direction_error)
    )


def chart_price_channels(bars: Sequence[Candle]) -> tuple[tuple[float, ...], ...]:
    low = log(min(c.low for c in bars))
    span = log(max(c.high for c in bars)) - low
    return tuple(
        tuple((log(getattr(c, name)) - low) / span for c in bars)
        if span
        else (0.5,) * len(bars)
        for name in ("open", "high", "low", "close")
    )


def chart_price_distance(left: Sequence[Candle], right: Sequence[Candle]) -> float:
    """Compare the four price traces with one log-price axis per chart."""

    return _price_trace_distance(
        chart_price_channels(left), chart_price_channels(right)
    )


def _price_trace_distance(left, right) -> float:
    return sqrt(
        sum(_aligned_rms(a, b) ** 2 for a, b in zip(left, right, strict=True)) / 4
    )


def score_components(
    query_feature: WindowFeature,
    candidate_feature: WindowFeature,
    query_candles: Sequence[Candle],
    candidate_candles: Sequence[Candle],
    query_source: QuerySourceType,
    *,
    band_fraction: float,
    warp_penalty: float,
    volume_price_share: float = 0.0,
) -> tuple[dict[str, float], set[str]]:
    if (
        query_source == QuerySourceType.IMAGE_EXTRACTED
        and query_feature.image_price_mask
        and candidate_candles
    ):
        observed = ObservedPricePattern(
            query_feature.image_price_channels, query_feature.image_price_mask
        )
        return observed.score_candles(candidate_candles), {
            "price_shape",
            "candle_shape",
            "wick",
        }
    query = [_column(query_feature, offset) for offset in range(4)]
    candidate = [_column(candidate_feature, offset) for offset in range(4)]
    profile_error = None
    chart_distance = None
    if query_source == QuerySourceType.DB_OHLCV and query_candles and candidate_candles:
        query_prices = chart_price_channels(query_candles)
        candidate_prices = chart_price_channels(candidate_candles)
        chart_distance = _price_trace_distance(query_prices, candidate_prices)
    if (
        query_source == QuerySourceType.IMAGE_EXTRACTED
        and query_feature.image_price_channels
        and candidate_candles
    ):
        price_channels = chart_price_channels(candidate_candles)
        chart_distance = _price_trace_distance(
            query_feature.image_price_channels, price_channels
        )
        turn = landmark_error(
            landmarks(query_feature.image_price_channels[3]),
            landmarks(price_channels[3]),
        )
        chart_distance = TRACE_SHARE * chart_distance + TURN_SHARE * float(turn[0])
        if len(query_feature.image_price_channels[0]) == query_feature.window_size:
            profile_error = float(
                measured_profile_error(
                    price_profile(query_feature.image_price_channels),
                    price_channels,
                    turn,
                )[0]
            )
    components = {
        "price_shape": price_shape_similarity(
            query[0],
            candidate[0],
            chart_distance=chart_distance,
            band_fraction=band_fraction,
            warp_penalty=warp_penalty,
        ),
        "candle_shape": max(0.0, 1.0 - _aligned_rms(query[1], candidate[1]) / 2.0),
        "wick": wick_similarity(query[2], query[3], candidate[2], candidate[3]),
        "volume_pattern": 0.0,
        "volatility": 0.0,
    }
    if profile_error is not None: components["price_shape"] = 0.5 * components["price_shape"] + 0.5 * (1 - profile_error)  # fmt: skip # noqa: E701
    active = {"price_shape", "candle_shape", "wick"}
    if query_source != QuerySourceType.DB_OHLCV:
        return components, active

    query_volume = log_quote_volumes(query_candles)
    candidate_volume = log_quote_volumes(candidate_candles)
    if query_volume is not None and candidate_volume is not None:
        similarity = volume_similarity(
            normalize_price_levels(query_volume), candidate_volume
        )
        query_turnover = cumulative_turnover(
            [bar.quote_volume for bar in query_candles]
        )
        candidate_turnover = cumulative_turnover(
            [bar.quote_volume for bar in candidate_candles]
        )
        penalty = float(turnover_penalty(query_turnover, candidate_turnover))
        if volume_price_share and query_turnover[-1] and candidate_turnover[-1]:
            penalty += (
                0.25
                * volume_price_share
                * float(
                    active_price_error(
                        query_prices,
                        candidate_prices,
                        query_turnover,
                        candidate_turnover,
                    )
                )
            )
        components["volume_pattern"] = max(0.0, similarity - penalty)
        active.add("volume_pattern")
    if len(query_candles) > 1 and len(candidate_candles) > 1:
        query_prices, candidate_prices = _aligned_series(
            [log(candle.close) for candle in query_candles],
            [log(candle.close) for candle in candidate_candles],
        )
        query_volatility = pstdev(query_prices)
        candidate_volatility = pstdev(candidate_prices)
        scale = max(query_volatility, candidate_volatility, 1e-12)
        components["volatility"] = max(
            0.0, 1.0 - abs(query_volatility - candidate_volatility) / scale
        )
        active.add("volatility")
    return components, active


def _column(feature: WindowFeature, offset: int) -> list[float]:
    return list(feature.vector[offset::PER_CANDLE_FEATURE_COUNT])


def _validate_series(values: Sequence[float]) -> None:
    if not values or any(not isfinite(value) for value in values):
        raise ValueError("series must be non-empty and contain only finite values")


def _aligned_series(
    left: Sequence[float], right: Sequence[float]
) -> tuple[list[float], list[float]]:
    """Align non-DTW scores to the longer series without discarding samples."""
    _validate_series(left)
    _validate_series(right)
    size = max(len(left), len(right))
    return resample_series(list(left), size), resample_series(list(right), size)


def prepare_channel_rms(
    query: Sequence[float], native_size: int
) -> Callable[[Sequence[float]], float]:
    """Align a validated query once for repeated comparisons at one native size."""
    length = max(len(query), native_size)
    expected = resample_series(list(query), length)
    divisor = sqrt(length)
    if native_size == length: return lambda values: dist(expected, values) / divisor  # fmt: skip # noqa: E701
    scale = (native_size - 1) / (length - 1)
    positions = [i * scale for i in range(length)]
    neighbors = [
        (int(p), min(int(p) + 1, native_size - 1), p - int(p)) for p in positions
    ]

    def measure(values):
        aligned = [
            values[left] * (1 - weight) + values[right] * weight
            for left, right, weight in neighbors
        ]
        return dist(expected, aligned) / divisor

    return measure


def _aligned_rms(left: Sequence[float], right: Sequence[float]) -> float:
    left, right = _aligned_series(left, right)
    return dist(left, right) / sqrt(len(left))


def wick_similarity(query_upper, query_lower, upper, lower) -> float:
    return max(
        0.0,
        1.0
        - (_aligned_rms(query_upper, upper) + _aligned_rms(query_lower, lower)) / 2.0,
    )


def log_quote_volumes(candles: Sequence[Candle]) -> list[float] | None:
    if not candles or any(candle.quote_volume is None for candle in candles):
        return None
    return [
        log1p(candle.quote_volume)
        for candle in candles
        if candle.quote_volume is not None
    ]


def volume_similarity(
    normalized_query: Sequence[float], log_volumes: list[float]
) -> float:
    return max(
        0.0, 1.0 - _aligned_rms(normalized_query, normalize_price_levels(log_volumes))
    )
