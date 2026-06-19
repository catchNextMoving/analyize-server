from math import isfinite, log

from app.domain.models import (
    FEATURE_VERSION,
    PER_CANDLE_FEATURE_COUNT,
    SUPPORTED_WINDOW_SIZES,
    Candle,
    WindowFeature,
)


def choose_window_size(candle_count: int) -> int:
    if candle_count <= 0:
        raise ValueError("candle_count must be greater than zero")
    return min(SUPPORTED_WINDOW_SIZES, key=lambda size: (abs(size - candle_count), size))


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

    target_window_size = window_size or choose_window_size(len(candles))
    dimension = embedding_dimension(target_window_size)
    per_candle_features = [_extract_per_candle_feature(candle) for candle in candles]

    price_levels = _normalize_minmax([feature[0] for feature in per_candle_features])
    signed_bodies = [feature[1] for feature in per_candle_features]
    upper_wicks = [feature[2] for feature in per_candle_features]
    lower_wicks = [feature[3] for feature in per_candle_features]

    resampled_columns = [
        _resample(price_levels, target_window_size),
        _resample(signed_bodies, target_window_size),
        _resample(upper_wicks, target_window_size),
        _resample(lower_wicks, target_window_size),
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


def _extract_per_candle_feature(candle: Candle) -> tuple[float, float, float, float]:
    if candle.close <= 0:
        raise ValueError("candle close price must be greater than zero")

    price_level = log(candle.close)
    price_range = candle.high - candle.low
    if price_range <= 0 or not isfinite(price_range):
        return price_level, 0.0, 0.0, 0.0

    signed_body_ratio = (candle.close - candle.open) / price_range
    upper_wick_ratio = (candle.high - max(candle.open, candle.close)) / price_range
    lower_wick_ratio = (min(candle.open, candle.close) - candle.low) / price_range

    return (
        price_level,
        _clamp(signed_body_ratio, -1.0, 1.0),
        _clamp(upper_wick_ratio, 0.0, 1.0),
        _clamp(lower_wick_ratio, 0.0, 1.0),
    )


def _normalize_minmax(values: list[float]) -> list[float]:
    min_value = min(values)
    max_value = max(values)
    if max_value == min_value:
        return [0.5 for _ in values]
    return [(value - min_value) / (max_value - min_value) for value in values]


def _resample(values: list[float], target_length: int) -> list[float]:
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


def _clamp(value: float, lower: float, upper: float) -> float:
    return max(lower, min(upper, value))
