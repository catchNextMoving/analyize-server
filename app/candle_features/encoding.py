from bisect import bisect_right
from math import isfinite, log

from app.candle_features.models import (
    FEATURE_VERSION,
    PER_CANDLE_FEATURE_COUNT,
    SUPPORTED_WINDOW_SIZES,
    CandleFeaturePoint,
    WindowFeature,
)
from app.market_data.models import Candle
from app.shared.numeric import clamp


def choose_window_size(candle_count: int) -> int:
    if candle_count <= 0:
        raise ValueError("candle_count must be greater than zero")
    return min(
        SUPPORTED_WINDOW_SIZES, key=lambda size: (abs(size - candle_count), size)
    )


def embedding_dimension(window_size: int) -> int:
    if window_size not in SUPPORTED_WINDOW_SIZES:
        raise ValueError(f"unsupported window_size: {window_size}")
    return window_size * PER_CANDLE_FEATURE_COUNT


def build_candle_window_feature(
    candles: list[Candle],
    window_size: int | None = None,
) -> WindowFeature:
    if not candles:
        raise ValueError("candles must not be empty")

    return build_feature_point_window_feature(
        candle_feature_points(candles),
        window_size=window_size,
    )


def candle_feature_points(candles: list[Candle]) -> list[CandleFeaturePoint]:
    return [_extract_per_candle_feature(candle) for candle in candles]


def build_feature_point_window_feature(
    points: list[CandleFeaturePoint],
    window_size: int | None = None,
    *,
    interval_offsets: tuple[int, ...] = (),
) -> WindowFeature:
    if not points:
        raise ValueError("feature points must not be empty")

    target_window_size = window_size or choose_window_size(len(points))
    dimension = embedding_dimension(target_window_size)
    price_levels = _normalize_minmax([point.price_level for point in points])
    signed_bodies = [point.signed_body_ratio for point in points]
    upper_wicks = [point.upper_wick_ratio for point in points]
    lower_wicks = [point.lower_wick_ratio for point in points]

    resampled_columns = [
        resample_series(channel, target_window_size, interval_offsets=interval_offsets)
        for channel in (price_levels, signed_bodies, upper_wicks, lower_wicks)
    ]

    vector: list[float] = []
    for index in range(target_window_size):
        vector.extend(column[index] for column in resampled_columns)

    return WindowFeature(
        window_size=target_window_size,
        dimension=dimension,
        feature_version=FEATURE_VERSION,
        vector=vector,
    )


def _extract_per_candle_feature(candle: Candle) -> CandleFeaturePoint:
    if candle.close <= 0:
        raise ValueError("candle close price must be greater than zero")

    price_level = log(candle.close)
    price_range = candle.high - candle.low
    if price_range <= 0 or not isfinite(price_range):
        return CandleFeaturePoint(
            price_level=price_level,
            signed_body_ratio=0.0,
            upper_wick_ratio=0.0,
            lower_wick_ratio=0.0,
            volume_ratio=None,
        )

    signed_body_ratio = (candle.close - candle.open) / price_range
    upper_wick_ratio = (candle.high - max(candle.open, candle.close)) / price_range
    lower_wick_ratio = (min(candle.open, candle.close) - candle.low) / price_range

    return CandleFeaturePoint(
        price_level=price_level,
        signed_body_ratio=clamp(signed_body_ratio, -1.0, 1.0),
        upper_wick_ratio=clamp(upper_wick_ratio, 0.0, 1.0),
        lower_wick_ratio=clamp(lower_wick_ratio, 0.0, 1.0),
        volume_ratio=None,
    )


def _normalize_minmax(values: list[float]) -> list[float]:
    min_value = min(values)
    max_value = max(values)
    if max_value == min_value:
        return [0.5 for _ in values]
    return [(value - min_value) / (max_value - min_value) for value in values]


def resample_series(
    values: list[float], target_length: int, *, interval_offsets: tuple[int, ...] = ()
) -> list[float]:
    if not interval_offsets and len(values) == target_length:
        return list(values)
    if len(values) == 1:
        return [values[0] for _ in range(target_length)]
    if target_length == 1:
        return [values[0]]

    last = interval_offsets[-1] if interval_offsets else len(values) - 1
    scale = last / (target_length - 1)
    result: list[float] = []
    for target_index in range(target_length):
        source_position = target_index * scale
        if interval_offsets:
            right_index = min(
                bisect_right(interval_offsets, source_position), len(values) - 1
            )
            left_index = right_index - 1
            left, right = interval_offsets[left_index], interval_offsets[right_index]
            ratio = (source_position - left) / (right - left)
        else:
            left_index = int(source_position)
            right_index = min(left_index + 1, len(values) - 1)
            ratio = source_position - left_index
        result.append(values[left_index] * (1 - ratio) + values[right_index] * ratio)
    return result
