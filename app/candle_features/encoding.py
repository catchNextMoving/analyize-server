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
    native_close_levels: tuple[float, ...] = (),
) -> WindowFeature:
    if not points:
        raise ValueError("feature points must not be empty")

    target_window_size = window_size or choose_window_size(len(points))
    dimension = embedding_dimension(target_window_size)
    price_levels = normalize_price_levels(
        list(native_close_levels)
        if native_close_levels
        else [point.price_level for point in points]
    )
    signed_bodies = [point.signed_body_ratio for point in points]
    upper_wicks = [point.upper_wick_ratio for point in points]
    lower_wicks = [point.lower_wick_ratio for point in points]

    resampled_columns = [
        resample_series(price_levels, target_window_size),
        resample_series(signed_bodies, target_window_size),
        resample_series(upper_wicks, target_window_size),
        resample_series(lower_wicks, target_window_size),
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

    body, upper, lower = candle_body_and_wicks(candle)
    return CandleFeaturePoint(
        price_level=log(candle.close),
        signed_body_ratio=body,
        upper_wick_ratio=upper,
        lower_wick_ratio=lower,
        volume_ratio=None,
    )


def candle_body_and_wicks(candle: Candle) -> tuple[float, float, float]:
    price_range = candle.high - candle.low
    if price_range <= 0 or not isfinite(price_range): return 0.0, 0.0, 0.0  # fmt: skip # noqa: E701
    return (
        clamp((candle.close - candle.open) / price_range, -1.0, 1.0),
        clamp((candle.high - max(candle.open, candle.close)) / price_range, 0.0, 1.0),
        clamp((min(candle.open, candle.close) - candle.low) / price_range, 0.0, 1.0),
    )


def normalize_price_levels(values: list[float]) -> list[float]:
    min_value = min(values)
    max_value = max(values)
    if max_value == min_value:
        return [0.5 for _ in values]
    return [(value - min_value) / (max_value - min_value) for value in values]


def resample_series(values: list[float], target_length: int) -> list[float]:
    if len(values) == target_length:
        return list(values)
    if len(values) == 1:
        return [values[0] for _ in range(target_length)]
    if target_length == 1:
        return [values[0]]

    scale = (len(values) - 1) / (target_length - 1)
    result: list[float] = []
    for target_index in range(target_length):
        source_position = target_index * scale
        left_index = int(source_position)
        right_index = min(left_index + 1, len(values) - 1)
        ratio = source_position - left_index
        result.append(values[left_index] * (1 - ratio) + values[right_index] * ratio)
    return result
