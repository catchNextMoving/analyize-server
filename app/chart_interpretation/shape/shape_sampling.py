from dataclasses import dataclass

from app.chart_interpretation.image.candle_detection import (
    prepare_color_candle_detection,
)
from app.chart_interpretation.image.candle_masks import (
    RawDetectedCandlePoint,
    dominant_body_bounds,
    dominant_close_y,
    infer_color_polarities,
)
from app.chart_interpretation.image.candle_sequence import (
    CandleSequence,
    attached_stem_bounds,
)
from app.chart_interpretation.image.chart_region import ChartRegionDetection
from app.chart_interpretation.shape.shape_normalization import (
    image_price_level,
    normalize_feature_price_levels,
)
from app.patterns.encoding import resample_series
from app.patterns.models import CandleFeaturePoint
from app.shared.numeric import clamp

_SAMPLES_PER_TARGET_CANDLE = 3
_LOCAL_BODY_SAMPLE_HALF_WIDTH_MULTIPLIER = 1.5
_LOCAL_BODY_SLOT_HALF_WIDTH_RATIO = 0.9
_DOMINANT_VERTICAL_MIN_SPAN = 0.08
_DOMINANT_VERTICAL_AVERAGE_MULTIPLIER = 2.0
_MAJOR_VERTICAL_MIN_SPAN = 0.30
_MAJOR_VERTICAL_AVERAGE_MULTIPLIER = 1.25
_MAJOR_VERTICAL_BODY_WIDTH_ADVANTAGE = 1.15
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


@dataclass(frozen=True)
class ImageShapePoint:
    price_level: float
    signed_body_ratio: float
    upper_wick_ratio: float
    lower_wick_ratio: float
    vertical_span: float = 0.0

    def to_feature_point(self) -> CandleFeaturePoint:
        return CandleFeaturePoint(
            price_level=self.price_level,
            signed_body_ratio=self.signed_body_ratio,
            upper_wick_ratio=self.upper_wick_ratio,
            lower_wick_ratio=self.lower_wick_ratio,
            volume_ratio=None,
        )


@dataclass(frozen=True)
class DetectedCandlePoint:
    x_position: float
    point: ImageShapePoint


@dataclass(frozen=True)
class ShapePointExtraction:
    points: list[CandleFeaturePoint]
    direct_detection_count: int = 0
    evidence_count: int = 0
    wick_detection_count: int = 0
    region_confidence: float = 0.0
    region_method: str | None = None
    region_fallback_used: bool = False


def extract_sequence_points(
    sequence: CandleSequence,
    region_detection: ChartRegionDetection,
    target_window_size: int,
) -> ShapePointExtraction:
    height = max(1, region_detection.region.height - 1)
    points = []
    display = []
    for candle in sequence.candles:
        if candle is None:
            points.append(None)
            display.append(None)
            continue
        span = max(1, candle.low - candle.high)
        body = (candle.body_bottom - candle.body_top) / span
        upper = (candle.body_top - candle.high) / span
        lower = (candle.low - candle.body_bottom) / span
        points.append(
            ImageShapePoint(
                1 - candle.close / height,
                body if candle.bullish else -body,
                upper,
                lower,
                span / height,
            )
        )
        # A wick is displayed only at its measured price, never at an invented extreme.
        upper_size = candle.body_top - candle.high
        lower_size = candle.low - candle.body_bottom
        y = candle.close
        if max(upper_size, lower_size) / height >= 0.05:
            y = candle.high if upper_size >= lower_size else candle.low
        display.append(1 - y / height)
    filled = _fill_missing_shape_points(points)
    observed = [i for i, value in enumerate(display) if value is not None]
    # Use the same interpolation locations for price and measured display levels.
    display_points = [
        None if value is None else ImageShapePoint(value, 0, 0, 0) for value in display
    ]
    display_levels = resample_series(
        [p.price_level for p in _fill_missing_shape_points(display_points)],
        target_window_size,
    )
    columns = [
        resample_series([getattr(p, attr) for p in filled], target_window_size)
        for attr in (
            "price_level",
            "signed_body_ratio",
            "upper_wick_ratio",
            "lower_wick_ratio",
        )
    ]
    close_min, close_max = min(columns[0]), max(columns[0])
    display_min, display_max = min(display_levels), max(display_levels)
    result = [
        CandleFeaturePoint(
            price_level=(columns[0][i] - close_min) / (close_max - close_min)
            if close_max > close_min
            else 0.5,
            signed_body_ratio=columns[1][i],
            upper_wick_ratio=columns[2][i],
            lower_wick_ratio=columns[3][i],
            display_price_level=(display_levels[i] - display_min)
            / (display_max - display_min)
            if display_max > display_min
            else 0.5,
        )
        for i in range(target_window_size)
    ]
    coverage = len(observed) / sequence.count
    return ShapePointExtraction(
        points=result,
        direct_detection_count=round(coverage * target_window_size),
        evidence_count=len(observed),
        wick_detection_count=sum(
            1
            for p in points
            if p is not None
            and (p.upper_wick_ratio > 0.02 or p.lower_wick_ratio > 0.02)
        ),
        region_confidence=region_detection.confidence,
        region_method=region_detection.method,
        region_fallback_used=region_detection.is_fallback,
    )


def extract_binned_candle_points(
    cv2,
    np,
    image,
    target_window_size: int,
) -> ShapePointExtraction:
    detection = prepare_color_candle_detection(
        cv2,
        np,
        image,
        target_window_size,
        trim_indicator_band=True,
    )
    if detection is None:
        return ShapePointExtraction(points=[])

    crop_height = detection.crop_height
    crop_width = detection.crop_width
    color_masks = detection.color_masks
    candle_mask = detection.candle_mask
    sample_bin_count = max(
        target_window_size * _SAMPLES_PER_TARGET_CANDLE,
        target_window_size,
    )
    bin_width = max(1, crop_width / sample_bin_count)
    raw_points: list[RawDetectedCandlePoint] = []
    for index in range(sample_bin_count):
        left = int(round(index * bin_width))
        right = min(crop_width, int(round((index + 1) * bin_width)))
        if right <= left:
            right = min(crop_width, left + 1)
        mask_slice = candle_mask[:, left:right]
        ys, _xs = np.where(mask_slice > 0)
        if len(ys) < 3:
            continue

        body_left, body_right = _local_body_detection_bounds(
            left,
            right,
            crop_width,
            target_window_size,
        )
        color_counts = [
            int(cv2.countNonZero(mask[:, body_left:body_right])) for mask in color_masks
        ]
        color_index = max(
            range(len(color_counts)),
            key=lambda index: color_counts[index],
        )
        raw_vertical_span = (int(np.max(ys)) - int(np.min(ys))) / max(
            1, crop_height - 1
        )
        if (
            detection.region_detection.method == "price_volume_split"
            and raw_vertical_span >= _MAJOR_VERTICAL_MIN_SPAN
        ):
            color_scores = [
                _body_color_score(np, mask[:, body_left:body_right])
                for mask in color_masks
            ]
            widest_color_index = max(
                range(len(color_scores)),
                key=lambda index: color_scores[index],
            )
            if (
                color_scores[widest_color_index][0]
                >= color_scores[color_index][0] * _MAJOR_VERTICAL_BODY_WIDTH_ADVANTAGE
            ):
                color_index = widest_color_index
        dominant_mask = color_masks[color_index][:, body_left:body_right]
        body_ys, _ = np.where(dominant_mask > 0)
        if len(body_ys) < 2:
            body_ys = ys

        body_top, body_bottom = dominant_body_bounds(np, dominant_mask, body_ys)
        center_column = min(
            dominant_mask.shape[1] - 1, max(0, (left + right) // 2 - body_left)
        )
        wick_top, wick_bottom = attached_stem_bounds(
            dominant_mask[:, center_column] > 0, body_top, body_bottom
        )
        total_range = max(1, wick_bottom - wick_top)
        raw_points.append(
            RawDetectedCandlePoint(
                x_position=float(((left + right) / 2) / max(1, crop_width - 1)),
                color_index=int(color_index),
                wick_top=wick_top,
                wick_bottom=wick_bottom,
                body_top=body_top,
                body_bottom=body_bottom,
                body_ys=body_ys,
                vertical_span=clamp(
                    total_range / max(1, crop_height - 1),
                    0.0,
                    1.0,
                ),
            )
        )

    if len(raw_points) < max(3, target_window_size // 8):
        return ShapePointExtraction(
            points=[],
            evidence_count=len(raw_points),
            region_confidence=detection.region_detection.confidence,
            region_method=detection.region_detection.method,
            region_fallback_used=detection.region_detection.is_fallback,
        )

    color_polarities = infer_color_polarities(
        raw_points,
        crop_height,
        detection.color_selection.polarity_hints,
    )
    detected_points = [
        _detected_point_from_raw(
            raw_point,
            crop_height,
            color_polarities.get(raw_point.color_index, True),
        )
        for raw_point in raw_points
    ]
    detected_points = _normalize_positioned_feature_x_range(detected_points)
    direct_bucket_count = len(
        {
            min(
                target_window_size - 1,
                int(point.x_position * target_window_size),
            )
            for point in detected_points
        }
    )
    wick_detection_count = sum(
        1
        for point in detected_points
        if point.point.upper_wick_ratio > 0.02 or point.point.lower_wick_ratio > 0.02
    )
    shape_points = bucket_positioned_feature_points(
        detected_points,
        target_window_size,
    )
    shape_points = _smooth_isolated_shape_noise(shape_points)
    shape_points = normalize_shape_price_levels(shape_points)
    return ShapePointExtraction(
        points=[point.to_feature_point() for point in shape_points],
        direct_detection_count=direct_bucket_count,
        evidence_count=len(detected_points),
        wick_detection_count=wick_detection_count,
        region_confidence=detection.region_detection.confidence,
        region_method=detection.region_detection.method,
        region_fallback_used=detection.region_detection.is_fallback,
    )


def _detected_point_from_raw(
    raw_point: RawDetectedCandlePoint,
    crop_height: int,
    is_bullish: bool,
) -> DetectedCandlePoint:
    total_range = max(1, raw_point.wick_bottom - raw_point.wick_top)
    close_y = dominant_close_y(
        raw_point.body_top,
        raw_point.body_bottom,
        is_bullish,
    )
    signed_body_ratio = (raw_point.body_bottom - raw_point.body_top) / total_range
    if not is_bullish:
        signed_body_ratio *= -1
    return DetectedCandlePoint(
        x_position=raw_point.x_position,
        point=ImageShapePoint(
            price_level=float(1.0 - (close_y / max(1, crop_height - 1))),
            signed_body_ratio=clamp(signed_body_ratio, -1.0, 1.0),
            upper_wick_ratio=clamp(
                (raw_point.body_top - raw_point.wick_top) / total_range,
                0.0,
                1.0,
            ),
            lower_wick_ratio=clamp(
                (raw_point.wick_bottom - raw_point.body_bottom) / total_range,
                0.0,
                1.0,
            ),
            vertical_span=raw_point.vertical_span,
        ),
    )


def _local_body_detection_bounds(
    left: int,
    right: int,
    crop_width: int,
    target_window_size: int,
) -> tuple[int, int]:
    center = (left + right) / 2
    candle_slot_width = crop_width / max(1, target_window_size)
    half_width = max(
        (right - left) * _LOCAL_BODY_SAMPLE_HALF_WIDTH_MULTIPLIER,
        candle_slot_width * _LOCAL_BODY_SLOT_HALF_WIDTH_RATIO,
    )
    body_left = max(0, int(round(center - half_width)))
    body_right = min(crop_width, int(round(center + half_width)))
    if body_right <= body_left:
        body_right = min(crop_width, body_left + 1)
    return body_left, body_right


def _body_color_score(np, mask) -> tuple[float, float, int, int]:
    row_counts = np.sum(mask > 0, axis=1)
    positive_counts = row_counts[row_counts > 0]
    if len(positive_counts) == 0:
        return 0.0, 0.0, 0, 0
    return (
        float(np.max(positive_counts)),
        float(np.percentile(positive_counts, 90)),
        -len(positive_counts),
        int(np.sum(positive_counts)),
    )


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
    if not points:
        return []
    min_price = min(point.price_level for point in points)
    max_price = max(point.price_level for point in points)
    if max_price == min_price:
        normalized_prices = [0.5 for _point in points]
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
    if len(points) < 3:
        return points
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
        if current.vertical_span > _ISOLATED_NOISE_MAX_VERTICAL_SPAN:
            continue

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
    if not positioned_points:
        return []
    sorted_points = sorted(positioned_points, key=lambda item: item.x_position)
    if target_window_size <= 1:
        return [sorted_points[-1].point]
    if len(sorted_points) == 1:
        return [sorted_points[0].point for _ in range(target_window_size)]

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
    if not should_preserve_extreme:
        return _mean_shape_point(bucket_points)

    reference = (
        previous_point.price_level if previous_point else sum(prices) / len(prices)
    )
    extreme_candidate = max(
        bucket_points,
        key=lambda point: abs(point.price_level - reference),
    )
    if extreme_candidate.vertical_span >= average_vertical_span * 1.35:
        return extreme_candidate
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

    if len(points) != 3:
        return points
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
    if len(positioned_points) <= 1:
        return positioned_points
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
    if not any(point is not None for point in points):
        return []

    next_valid: list[int | None] = [None] * len(points)
    next_index: int | None = None
    for index in range(len(points) - 1, -1, -1):
        if points[index] is not None:
            next_index = index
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


def _lerp(left: float, right: float, ratio: float) -> float:
    return left + (right - left) * ratio


__all__ = [
    "DetectedCandlePoint",
    "ImageShapePoint",
    "ShapePointExtraction",
    "bucket_positioned_feature_points",
    "extract_binned_candle_points",
    "normalize_shape_price_levels",
    "remove_isolated_bucket_price_outlier",
    "with_normalized_feature_points",
]
