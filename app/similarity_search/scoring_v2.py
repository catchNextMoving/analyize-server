"""Price-shape-first V2 scoring over the existing four-channel feature."""

from collections.abc import Sequence
from math import ceil, floor, isfinite, log, log1p, sqrt
from statistics import pstdev

from app.candle_features.encoding import resample_series
from app.candle_features.models import PER_CANDLE_FEATURE_COUNT, WindowFeature
from app.market_data.models import Candle
from app.shared.enums import QuerySourceType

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
    direction = sum(
        _sign(right_value - left_value) == _sign(other_right - other_left)
        for left_value, right_value, other_left, other_right in zip(
            coarse_left,
            coarse_left[1:],
            coarse_right,
            coarse_right[1:],
            strict=False,
        )
    ) / (DIRECTION_POINTS - 1)
    return (
        0.7 * max(0.0, 1.0 - elastic)
        + 0.2 * max(0.0, 1.0 - rms_distance(left_samples, right_samples))
        + 0.1 * direction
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
) -> tuple[dict[str, float], set[str]]:
    query = [_column(query_feature, offset) for offset in range(4)]
    candidate = [_column(candidate_feature, offset) for offset in range(4)]
    components = {
        "price_shape": price_shape_similarity(
            query[0],
            candidate[0],
            band_fraction=band_fraction,
            warp_penalty=warp_penalty,
        ),
        "candle_shape": max(0.0, 1.0 - _aligned_rms(query[1], candidate[1]) / 2.0),
        "wick": max(
            0.0,
            1.0
            - (
                _aligned_rms(query[2], candidate[2])
                + _aligned_rms(query[3], candidate[3])
            )
            / 2.0,
        ),
        "volume_pattern": 0.0,
        "volatility": 0.0,
    }
    active = {"price_shape", "candle_shape", "wick"}
    if query_source != QuerySourceType.DB_OHLCV:
        return components, active

    query_volume = _volume(query_candles)
    candidate_volume = _volume(candidate_candles)
    if query_volume is not None and candidate_volume is not None:
        components["volume_pattern"] = max(
            0.0,
            1.0
            - _aligned_rms(_normalized(query_volume), _normalized(candidate_volume)),
        )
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


def _aligned_rms(left: Sequence[float], right: Sequence[float]) -> float:
    return rms_distance(*_aligned_series(left, right))


def _volume(candles: Sequence[Candle]) -> list[float] | None:
    if not candles or any(candle.quote_volume is None for candle in candles):
        return None
    return [
        log1p(candle.quote_volume)
        for candle in candles
        if candle.quote_volume is not None
    ]


def _normalized(values: list[float]) -> list[float]:
    low, high = min(values), max(values)
    if high == low:
        return [0.5] * len(values)
    return [(value - low) / (high - low) for value in values]


def _sign(value: float) -> int:
    return 1 if value > 1e-9 else -1 if value < -1e-9 else 0
