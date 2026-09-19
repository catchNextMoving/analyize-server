"""Price-shape-first V2 scoring over the existing four-channel feature."""

from collections.abc import Sequence
from math import floor, isfinite, log, log1p, sqrt
from statistics import pstdev

from app.market_data.models import Candle
from app.patterns.encoding import resample_series
from app.patterns.models import PER_CANDLE_FEATURE_COUNT, WindowFeature
from app.shared.enums import QuerySourceType

SCORING_POINTS = 96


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
    """Return endpoint-anchored DTW distance inside a bounded time band."""

    validate_alignment_policy(band_fraction, warp_penalty)
    if not left or len(left) != len(right):
        raise ValueError("non-empty series of equal lengths are required")
    count = len(left)
    radius = floor((count - 1) * band_fraction)
    previous = [float("inf")] * (count + 1)
    previous[0] = 0.0
    for index, left_value in enumerate(left, start=1):
        current = [float("inf")] * (count + 1)
        for right_index in range(
            max(1, index - radius), min(count, index + radius) + 1
        ):
            current[right_index] = (left_value - right[right_index - 1]) ** 2 + min(
                previous[right_index - 1],
                previous[right_index] + warp_penalty,
                current[right_index - 1] + warp_penalty,
            )
        previous = current
    return sqrt(previous[count] / count)


def price_shape_similarity(
    left: Sequence[float],
    right: Sequence[float],
    *,
    band_fraction: float = 0.1,
    warp_penalty: float = 0.05,
) -> float:
    left_samples = resample_series(list(left), SCORING_POINTS)
    right_samples = resample_series(list(right), SCORING_POINTS)
    elastic = bounded_dtw_distance(
        left_samples,
        right_samples,
        band_fraction=band_fraction,
        warp_penalty=warp_penalty,
    )
    coarse_left = resample_series(left_samples, 12)
    coarse_right = resample_series(right_samples, 12)
    direction = (
        sum(
            _sign(right_value - left_value) == _sign(other_right - other_left)
            for left_value, right_value, other_left, other_right in zip(
                coarse_left,
                coarse_left[1:],
                coarse_right,
                coarse_right[1:],
                strict=False,
            )
        )
        / 11
    )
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
        "candle_shape": max(0.0, 1.0 - rms_distance(query[1], candidate[1]) / 2.0),
        "wick": max(
            0.0,
            1.0
            - (
                rms_distance(query[2], candidate[2])
                + rms_distance(query[3], candidate[3])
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
            - rms_distance(_normalized(query_volume), _normalized(candidate_volume)),
        )
        active.add("volume_pattern")
    if len(query_candles) > 1 and len(candidate_candles) > 1:
        query_volatility = pstdev(
            resample_series(
                [log(candle.close) for candle in query_candles], SCORING_POINTS
            )
        )
        candidate_volatility = pstdev(
            resample_series(
                [log(candle.close) for candle in candidate_candles], SCORING_POINTS
            )
        )
        scale = max(query_volatility, candidate_volatility, 1e-12)
        components["volatility"] = max(
            0.0, 1.0 - abs(query_volatility - candidate_volatility) / scale
        )
        active.add("volatility")
    return components, active


def _column(feature: WindowFeature, offset: int) -> list[float]:
    return resample_series(
        list(feature.vector[offset::PER_CANDLE_FEATURE_COUNT]), SCORING_POINTS
    )


def _volume(candles: Sequence[Candle]) -> list[float] | None:
    if not candles or any(candle.quote_volume is None for candle in candles):
        return None
    return resample_series(
        [
            log1p(candle.quote_volume)
            for candle in candles
            if candle.quote_volume is not None
        ],
        SCORING_POINTS,
    )


def _normalized(values: list[float]) -> list[float]:
    low, high = min(values), max(values)
    if high == low:
        return [0.5] * len(values)
    return [(value - low) / (high - low) for value in values]


def _sign(value: float) -> int:
    return 1 if value > 1e-9 else -1 if value < -1e-9 else 0
