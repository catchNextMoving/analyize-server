from app.chart_interpretation.shape.shape_models import (
    DetectedCandlePoint,
    ImageShapePoint,
    ShapePointExtraction,
)
from app.chart_interpretation.shape.shape_normalization import (
    image_price_level,
    normalize_feature_price_levels,
)

_MAJOR_VERTICAL_MIN_SPAN = 0.30
_DOMINANT_VERTICAL_MIN_SPAN = 0.08
_DOMINANT_VERTICAL_AVERAGE_MULTIPLIER = 2.0
_MAJOR_VERTICAL_AVERAGE_MULTIPLIER = 1.25
_EXTREME_PRICE_SPREAD_THRESHOLD = 0.18
_EXTREME_VERTICAL_SPAN_THRESHOLD = 0.35
_MIXED_EXTREME_PRICE_SPREAD_THRESHOLD = 0.12
_MIXED_EXTREME_VERTICAL_SPAN_THRESHOLD = 0.14
_BUCKET_SUPPORT_MAX_PRICE_GAP = 0.08
_BUCKET_ISOLATED_OUTLIER_MIN_GAP = 0.16
_BUCKET_BODY_SUPPORTED_RATIO = 0.25
_BUCKET_WICK_ONLY_RATIO = 0.12
_DUPLICATE_BODY_MIN_ABS_RATIO = 0.90
_DUPLICATE_BODY_NEIGHBOR_WICK_MIN_RATIO = 0.70
_DUPLICATE_BODY_MIN_PRICE_GAP = 0.15
_ISOLATED_NOISE_MAX_POSITION_RATIO = 0.42
_ISOLATED_NOISE_MAX_VERTICAL_SPAN = 0.32


def with_normalized_feature_points(
    extraction: ShapePointExtraction,
) -> ShapePointExtraction:
    return ShapePointExtraction(
        points=normalize_feature_price_levels(extraction.points),
        direct_detection_count=extraction.direct_detection_count,
        evidence_count=extraction.evidence_count,
        wick_detection_count=extraction.wick_detection_count,
        region_confidence=extraction.region_confidence,
        region_method=extraction.region_method,
        region_fallback_used=extraction.region_fallback_used,
    )


def normalize_shape_price_levels(
    points: list[ImageShapePoint],
) -> list[ImageShapePoint]:
    if not points: return []  # fmt: skip # noqa: E701
    min_price = min(point.price_level for point in points)
    max_price = max(point.price_level for point in points)
    if max_price == min_price: normalized_prices = [0.5 for _point in points]  # fmt: skip # noqa: E701
    else:
        normalized_prices = [
            (point.price_level - min_price) / (max_price - min_price)
            for point in points
        ]
    return [
        ImageShapePoint(
            price_level=float(image_price_level(price_level)),
            signed_body_ratio=point.signed_body_ratio,
            upper_wick_ratio=point.upper_wick_ratio,
            lower_wick_ratio=point.lower_wick_ratio,
            vertical_span=point.vertical_span,
        )
        for point, price_level in zip(points, normalized_prices, strict=True)
    ]


def _smooth_isolated_shape_noise(
    points: list[ImageShapePoint],
) -> list[ImageShapePoint]:
    if len(points) < 3: return points  # fmt: skip # noqa: E701
    smoothed = list(points)
    for index in range(1, len(points) - 1):
        previous = points[index - 1]
        current = points[index]
        next_point = points[index + 1]
        is_duplicate_body_interpretation = _is_duplicate_body_interpretation(
            previous,
            current,
            next_point,
        )
        if (
            index >= int(len(points) * _ISOLATED_NOISE_MAX_POSITION_RATIO)
            and not is_duplicate_body_interpretation
        ):
            continue
        if current.vertical_span > _ISOLATED_NOISE_MAX_VERTICAL_SPAN: continue  # fmt: skip # noqa: E701

        neighbor_average = (previous.price_level + next_point.price_level) / 2
        local_peak = (
            current.price_level > previous.price_level
            and current.price_level > next_point.price_level
        )
        local_valley = (
            current.price_level < previous.price_level
            and current.price_level < next_point.price_level
        )
        neighbor_gap = abs(previous.price_level - next_point.price_level)
        isolated_move = abs(current.price_level - neighbor_average)
        if (
            (local_peak or local_valley)
            and isolated_move > 0.055
            and neighbor_gap < 0.16
        ):
            smoothed[index] = ImageShapePoint(
                price_level=neighbor_average,
                signed_body_ratio=(
                    previous.signed_body_ratio + next_point.signed_body_ratio
                )
                / 2,
                upper_wick_ratio=(
                    previous.upper_wick_ratio + next_point.upper_wick_ratio
                )
                / 2,
                lower_wick_ratio=(
                    previous.lower_wick_ratio + next_point.lower_wick_ratio
                )
                / 2,
                vertical_span=(previous.vertical_span + next_point.vertical_span) / 2,
            )
    return smoothed


def _is_duplicate_body_interpretation(
    previous: ImageShapePoint,
    current: ImageShapePoint,
    next_point: ImageShapePoint,
) -> bool:
    has_full_body = abs(current.signed_body_ratio) >= _DUPLICATE_BODY_MIN_ABS_RATIO
    duplicates_upper_wick = (
        max(previous.upper_wick_ratio, next_point.upper_wick_ratio)
        >= _DUPLICATE_BODY_NEIGHBOR_WICK_MIN_RATIO
        and current.price_level
        >= max(previous.price_level, next_point.price_level)
        + _DUPLICATE_BODY_MIN_PRICE_GAP
    )
    duplicates_lower_wick = (
        max(previous.lower_wick_ratio, next_point.lower_wick_ratio)
        >= _DUPLICATE_BODY_NEIGHBOR_WICK_MIN_RATIO
        and current.price_level
        <= min(previous.price_level, next_point.price_level)
        - _DUPLICATE_BODY_MIN_PRICE_GAP
    )
    return has_full_body and (duplicates_upper_wick or duplicates_lower_wick)


def bucket_positioned_feature_points(
    positioned_points: list[DetectedCandlePoint],
    target_window_size: int,
) -> list[ImageShapePoint]:
    if not positioned_points: return []  # fmt: skip # noqa: E701
    sorted_points = sorted(positioned_points, key=lambda item: item.x_position)
    if target_window_size <= 1: return [sorted_points[-1].point]  # fmt: skip # noqa: E701
    if len(sorted_points) == 1: return [sorted_points[0].point for _ in range(target_window_size)]  # fmt: skip # noqa: E701

    bucketed: list[ImageShapePoint | None] = []
    previous_point: ImageShapePoint | None = None
    for index in range(target_window_size):
        left_bound = index / target_window_size
        right_bound = (
            (index + 1) / target_window_size
            if index < target_window_size - 1
            else 1.000001
        )
        bucket_points = [
            candidate.point
            for candidate in sorted_points
            if left_bound <= candidate.x_position < right_bound
        ]
        if not bucket_points:
            bucketed.append(None)
            continue

        chosen = _choose_bucket_point(bucket_points, previous_point)
        bucketed.append(chosen)
        previous_point = chosen

    return _fill_missing_shape_points(bucketed)


def _choose_bucket_point(
    bucket_points: list[ImageShapePoint],
    previous_point: ImageShapePoint | None,
) -> ImageShapePoint:
    bucket_points = remove_isolated_bucket_price_outlier(bucket_points)
    prices = [point.price_level for point in bucket_points]
    vertical_spans = [point.vertical_span for point in bucket_points]
    price_spread = max(prices) - min(prices)
    max_vertical_span = max(vertical_spans)
    average_vertical_span = sum(vertical_spans) / len(vertical_spans)
    has_mixed_directions = any(
        point.signed_body_ratio > 0 for point in bucket_points
    ) and any(point.signed_body_ratio < 0 for point in bucket_points)
    has_dominant_vertical_candle = (
        has_mixed_directions
        and max_vertical_span > _DOMINANT_VERTICAL_MIN_SPAN
        and max_vertical_span
        >= average_vertical_span * _DOMINANT_VERTICAL_AVERAGE_MULTIPLIER
    )
    has_major_vertical_candle = (
        max_vertical_span >= _MAJOR_VERTICAL_MIN_SPAN
        and max_vertical_span
        >= average_vertical_span * _MAJOR_VERTICAL_AVERAGE_MULTIPLIER
    )
    should_preserve_extreme = (
        price_spread > _EXTREME_PRICE_SPREAD_THRESHOLD
        and max_vertical_span > _EXTREME_VERTICAL_SPAN_THRESHOLD
    ) or (
        price_spread > _MIXED_EXTREME_PRICE_SPREAD_THRESHOLD
        and max_vertical_span > _MIXED_EXTREME_VERTICAL_SPAN_THRESHOLD
        and has_mixed_directions
    )
    if has_dominant_vertical_candle or has_major_vertical_candle:
        return max(bucket_points, key=lambda point: point.vertical_span)
    if not should_preserve_extreme: return _mean_shape_point(bucket_points)  # fmt: skip # noqa: E701

    reference = (
        previous_point.price_level if previous_point else sum(prices) / len(prices)
    )
    extreme_candidate = max(
        bucket_points,
        key=lambda point: abs(point.price_level - reference),
    )
    if extreme_candidate.vertical_span >= average_vertical_span * 1.35: return extreme_candidate  # fmt: skip # noqa: E701
    return _mean_shape_point(bucket_points)


def remove_isolated_bucket_price_outlier(
    points: list[ImageShapePoint],
) -> list[ImageShapePoint]:
    """Remove a lone close-price detection when the other samples agree."""
    if len(points) == 2:
        price_gap = abs(points[0].price_level - points[1].price_level)
        body_supported = max(points, key=lambda point: abs(point.signed_body_ratio))
        wick_only = min(points, key=lambda point: abs(point.signed_body_ratio))
        if (
            price_gap >= _BUCKET_ISOLATED_OUTLIER_MIN_GAP
            and abs(body_supported.signed_body_ratio) >= _BUCKET_BODY_SUPPORTED_RATIO
            and abs(wick_only.signed_body_ratio) <= _BUCKET_WICK_ONLY_RATIO
        ):
            return [body_supported]
        return points

    if len(points) != 3: return points  # fmt: skip # noqa: E701
    ordered = sorted(points, key=lambda point: point.price_level)
    lower_gap = ordered[1].price_level - ordered[0].price_level
    upper_gap = ordered[2].price_level - ordered[1].price_level
    if (
        lower_gap >= _BUCKET_ISOLATED_OUTLIER_MIN_GAP
        and upper_gap <= _BUCKET_SUPPORT_MAX_PRICE_GAP
    ):
        return ordered[1:]
    if (
        upper_gap >= _BUCKET_ISOLATED_OUTLIER_MIN_GAP
        and lower_gap <= _BUCKET_SUPPORT_MAX_PRICE_GAP
    ):
        return ordered[:2]
    return points


def _normalize_positioned_feature_x_range(
    positioned_points: list[DetectedCandlePoint],
) -> list[DetectedCandlePoint]:
    if len(positioned_points) <= 1: return positioned_points  # fmt: skip # noqa: E701
    x_values = [candidate.x_position for candidate in positioned_points]
    x_min = min(x_values)
    x_max = max(x_values)
    if x_max == x_min:
        return [
            DetectedCandlePoint(x_position=0.0, point=candidate.point)
            for candidate in positioned_points
        ]
    return [
        DetectedCandlePoint(
            x_position=(candidate.x_position - x_min) / (x_max - x_min),
            point=candidate.point,
        )
        for candidate in positioned_points
    ]


def _fill_missing_shape_points(
    points: list[ImageShapePoint | None],
) -> list[ImageShapePoint]:
    if not any(point is not None for point in points): return []  # fmt: skip # noqa: E701

    next_valid: list[int | None] = [None] * len(points)
    next_index: int | None = None
    for index in range(len(points) - 1, -1, -1):
        if points[index] is not None: next_index = index  # fmt: skip # noqa: E701
        next_valid[index] = next_index

    filled: list[ImageShapePoint] = []
    previous_index: int | None = None
    for index, point in enumerate(points):
        if point is not None:
            filled.append(point)
            previous_index = index
            continue
        following_index = next_valid[index]
        if previous_index is None:
            assert following_index is not None
            following_point = points[following_index]
            assert following_point is not None
            filled.append(following_point)
            continue
        if following_index is None:
            previous_point = points[previous_index]
            assert previous_point is not None
            filled.append(previous_point)
            continue

        previous_point = points[previous_index]
        following_point = points[following_index]
        assert previous_point is not None
        assert following_point is not None
        ratio = (index - previous_index) / (following_index - previous_index)
        filled.append(
            _interpolate_shape_point(
                previous_point,
                following_point,
                ratio,
            )
        )
    return filled


def _mean_shape_point(points: list[ImageShapePoint]) -> ImageShapePoint:
    count = len(points)
    return ImageShapePoint(
        price_level=sum(point.price_level for point in points) / count,
        signed_body_ratio=sum(point.signed_body_ratio for point in points) / count,
        upper_wick_ratio=sum(point.upper_wick_ratio for point in points) / count,
        lower_wick_ratio=sum(point.lower_wick_ratio for point in points) / count,
        vertical_span=sum(point.vertical_span for point in points) / count,
    )


def _interpolate_shape_point(
    left: ImageShapePoint,
    right: ImageShapePoint,
    ratio: float,
) -> ImageShapePoint:
    return ImageShapePoint(
        price_level=_lerp(left.price_level, right.price_level, ratio),
        signed_body_ratio=_lerp(
            left.signed_body_ratio,
            right.signed_body_ratio,
            ratio,
        ),
        upper_wick_ratio=_lerp(
            left.upper_wick_ratio,
            right.upper_wick_ratio,
            ratio,
        ),
        lower_wick_ratio=_lerp(
            left.lower_wick_ratio,
            right.lower_wick_ratio,
            ratio,
        ),
        vertical_span=_lerp(left.vertical_span, right.vertical_span, ratio),
    )


def _lerp(left: float, right: float, ratio: float) -> float: return left + (right - left) * ratio  # fmt: skip
