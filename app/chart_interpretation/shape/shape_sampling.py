from app.candle_features.encoding import resample_series
from app.candle_features.models import CandleFeaturePoint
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
from app.chart_interpretation.shape.shape_models import (
    DetectedCandlePoint,
    ImageShapePoint,
    ShapePointExtraction,
)
from app.chart_interpretation.shape.shape_postprocessing import (
    _MAJOR_VERTICAL_MIN_SPAN,
    _fill_missing_shape_points,
    _normalize_positioned_feature_x_range,
    _smooth_isolated_shape_noise,
    bucket_positioned_feature_points,
    normalize_shape_price_levels,
)
from app.shared.numeric import clamp

_SAMPLES_PER_TARGET_CANDLE = 3
_LOCAL_BODY_SAMPLE_HALF_WIDTH_MULTIPLIER = 1.5
_LOCAL_BODY_SLOT_HALF_WIDTH_RATIO = 0.9
_MAJOR_VERTICAL_BODY_WIDTH_ADVANTAGE = 1.15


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
