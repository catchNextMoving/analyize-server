from app.domain.models import CandleFeaturePoint
from app.features.candle_detection import sparse_monochrome_foreground
from app.features.candle_masks import (
    clean_monochrome_component_mask,
    remove_floating_ui_components,
)
from app.features.chart_region import detect_chart_region
from app.features.shape_normalization import fill_missing_feature_points
from app.features.shape_sampling import ShapePointExtraction


def extract_colored_candle_points(
    cv2,
    np,
    image,
    target_window_size: int,
) -> ShapePointExtraction:
    region_detection = detect_chart_region(cv2, np, image, target_window_size)
    y_start, y_end, x_start, x_end = region_detection.region.as_tuple()
    crop = image[y_start:y_end, x_start:x_end]
    if crop.size == 0:
        return ShapePointExtraction(
            points=[],
            region_confidence=region_detection.confidence,
            region_method=region_detection.method,
            region_fallback_used=region_detection.is_fallback,
        )
    height, width = crop.shape[:2]
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)

    green_mask = cv2.inRange(
        hsv,
        np.array([55, 35, 35]),
        np.array([95, 255, 255]),
    )
    red_mask_low = cv2.inRange(
        hsv,
        np.array([0, 35, 35]),
        np.array([12, 255, 255]),
    )
    red_mask_high = cv2.inRange(
        hsv,
        np.array([160, 35, 35]),
        np.array([179, 255, 255]),
    )
    red_mask = cv2.bitwise_or(red_mask_low, red_mask_high)
    candle_mask = cv2.bitwise_or(green_mask, red_mask)

    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (2, 2))
    candle_mask = cv2.morphologyEx(
        candle_mask,
        cv2.MORPH_CLOSE,
        kernel,
    )
    contours, _ = cv2.findContours(
        candle_mask,
        cv2.RETR_EXTERNAL,
        cv2.CHAIN_APPROX_SIMPLE,
    )

    body_candidates: list[tuple[int, int, int, int, bool]] = []
    min_body_width = max(2, width // 500)
    min_body_height = max(3, height // 150)
    max_body_width = max(6, width // max(8, target_window_size // 2))
    for contour in contours:
        x, y, body_width, body_height = cv2.boundingRect(contour)
        if (
            body_width < min_body_width
            or body_height < min_body_height
            or body_width > max_body_width
        ):
            continue
        if y < height * 0.03 or y + body_height > height * 0.97:
            continue
        green_area = int(
            cv2.countNonZero(
                green_mask[y : y + body_height, x : x + body_width]
            )
        )
        red_area = int(
            cv2.countNonZero(
                red_mask[y : y + body_height, x : x + body_width]
            )
        )
        if green_area + red_area < max(3, body_width * body_height * 0.2):
            continue
        body_candidates.append(
            (
                x,
                y,
                body_width,
                body_height,
                green_area >= red_area,
            )
        )

    if not body_candidates:
        return ShapePointExtraction(
            points=[],
            region_confidence=region_detection.confidence,
            region_method=region_detection.method,
            region_fallback_used=region_detection.is_fallback,
        )

    merged_bodies = _merge_nearby_bodies(body_candidates)
    points = [
        _colored_feature_point(
            np,
            candle_mask,
            width,
            height,
            body,
        )
        for body in merged_bodies
    ]
    return ShapePointExtraction(
        points=points,
        direct_detection_count=len(merged_bodies),
        evidence_count=len(merged_bodies),
        wick_detection_count=sum(
            1
            for point in points
            if point.upper_wick_ratio > 0.02
            or point.lower_wick_ratio > 0.02
        ),
        region_confidence=region_detection.confidence,
        region_method=region_detection.method,
        region_fallback_used=region_detection.is_fallback,
    )


def _colored_feature_point(
    np,
    candle_mask,
    width: int,
    height: int,
    body: tuple[int, int, int, int, bool],
) -> CandleFeaturePoint:
    x, y, body_width, body_height, is_bullish = body
    x_start = max(0, x - max(1, body_width // 2))
    x_end = min(width, x + body_width + max(1, body_width // 2))
    ys = np.where(candle_mask[:, x_start:x_end] > 0)[0]
    wick_top = y if len(ys) == 0 else int(max(0, ys.min()))
    wick_bottom = (
        y + body_height
        if len(ys) == 0
        else int(min(height - 1, ys.max()))
    )
    body_top = y
    body_bottom = y + body_height
    total_range = max(1, wick_bottom - wick_top)
    close_y = body_top if is_bullish else body_bottom
    signed_body_ratio = body_height / total_range
    if not is_bullish:
        signed_body_ratio *= -1
    return CandleFeaturePoint(
        price_level=float(1.0 - (close_y / max(1, height - 1))),
        signed_body_ratio=_clamp(signed_body_ratio, -1.0, 1.0),
        upper_wick_ratio=_clamp(
            (body_top - wick_top) / total_range,
            0.0,
            1.0,
        ),
        lower_wick_ratio=_clamp(
            (wick_bottom - body_bottom) / total_range,
            0.0,
            1.0,
        ),
    )


def extract_monochrome_candle_points(
    cv2,
    np,
    image,
    target_window_size: int,
) -> ShapePointExtraction:
    region_detection = detect_chart_region(cv2, np, image, target_window_size)
    y_start, y_end, x_start, x_end = region_detection.region.as_tuple()
    crop = image[y_start:y_end, x_start:x_end]
    if crop.size == 0:
        return ShapePointExtraction(
            points=[],
            region_confidence=region_detection.confidence,
            region_method=region_detection.method,
            region_fallback_used=region_detection.is_fallback,
        )

    crop_height, crop_width = crop.shape[:2]
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    blurred = cv2.GaussianBlur(gray, (3, 3), 0)
    edges = cv2.Canny(blurred, 40, 120)
    dark_mask = cv2.inRange(gray, 0, 90)
    light_mask = cv2.inRange(gray, 165, 255)
    foreground_mask = sparse_monochrome_foreground(
        cv2,
        dark_mask,
        light_mask,
    )
    candle_mask = cv2.bitwise_or(edges, foreground_mask)
    candle_mask = remove_floating_ui_components(
        cv2,
        np,
        candle_mask,
        dark_mask,
    )
    candle_mask = clean_monochrome_component_mask(
        cv2,
        np,
        candle_mask,
        target_window_size,
    )

    raw_points, valid_count = _monochrome_feature_points(
        np,
        candle_mask,
        crop_height,
        crop_width,
        target_window_size,
    )
    if valid_count < max(3, target_window_size // 8):
        return ShapePointExtraction(
            points=[],
            direct_detection_count=valid_count,
            evidence_count=valid_count,
            region_confidence=region_detection.confidence,
            region_method=region_detection.method,
            region_fallback_used=region_detection.is_fallback,
        )
    filled_points = fill_missing_feature_points(raw_points)
    return ShapePointExtraction(
        points=filled_points,
        direct_detection_count=valid_count,
        evidence_count=valid_count,
        wick_detection_count=sum(
            1
            for point in raw_points
            if point is not None
            and (
                point.upper_wick_ratio > 0.02
                or point.lower_wick_ratio > 0.02
            )
        ),
        region_confidence=region_detection.confidence,
        region_method=region_detection.method,
        region_fallback_used=region_detection.is_fallback,
    )


def _monochrome_feature_points(
    np,
    candle_mask,
    crop_height: int,
    crop_width: int,
    target_window_size: int,
) -> tuple[list[CandleFeaturePoint | None], int]:
    bin_width = max(1, crop_width / target_window_size)
    raw_points: list[CandleFeaturePoint | None] = []
    valid_count = 0
    previous_price_level: float | None = None
    for index in range(target_window_size):
        left = int(round(index * bin_width))
        right = min(crop_width, int(round((index + 1) * bin_width)))
        if right <= left:
            right = min(crop_width, left + 1)
        mask_slice = candle_mask[:, left:right]
        ys, _xs = np.where(mask_slice > 0)
        if len(ys) < 3:
            raw_points.append(None)
            continue

        wick_top = int(np.min(ys))
        wick_bottom = int(np.max(ys))
        column_density = np.sum(mask_slice > 0, axis=1)
        dense_threshold = max(
            1,
            int(np.percentile(column_density[column_density > 0], 65)),
        )
        body_rows = np.where(column_density >= dense_threshold)[0]
        if len(body_rows) < 2:
            body_top = int(np.percentile(ys, 25))
            body_bottom = int(np.percentile(ys, 75))
        else:
            body_top = int(np.min(body_rows))
            body_bottom = int(np.max(body_rows))

        total_range = max(1, wick_bottom - wick_top)
        center_y = (body_top + body_bottom) / 2
        price_level = 1.0 - (center_y / max(1, crop_height - 1))
        inferred_sign = 0.0
        if previous_price_level is not None:
            inferred_sign = 1.0 if price_level >= previous_price_level else -1.0
        previous_price_level = price_level
        raw_points.append(
            CandleFeaturePoint(
                price_level=float(price_level),
                signed_body_ratio=_clamp(
                    inferred_sign * ((body_bottom - body_top) / total_range),
                    -1.0,
                    1.0,
                ),
                upper_wick_ratio=_clamp(
                    (body_top - wick_top) / total_range,
                    0.0,
                    1.0,
                ),
                lower_wick_ratio=_clamp(
                    (wick_bottom - body_bottom) / total_range,
                    0.0,
                    1.0,
                ),
            )
        )
        valid_count += 1
    return raw_points, valid_count


def _merge_nearby_bodies(
    bodies: list[tuple[int, int, int, int, bool]],
) -> list[tuple[int, int, int, int, bool]]:
    sorted_bodies = sorted(bodies, key=lambda body: body[0])
    merged: list[tuple[int, int, int, int, bool]] = []
    for body in sorted_bodies:
        if not merged:
            merged.append(body)
            continue
        previous = merged[-1]
        previous_center = previous[0] + previous[2] / 2
        current_center = body[0] + body[2] / 2
        if abs(current_center - previous_center) <= max(previous[2], body[2]):
            merged[-1] = _merge_body(previous, body)
        else:
            merged.append(body)
    return merged


def _merge_body(
    left: tuple[int, int, int, int, bool],
    right: tuple[int, int, int, int, bool],
) -> tuple[int, int, int, int, bool]:
    x1 = min(left[0], right[0])
    y1 = min(left[1], right[1])
    x2 = max(left[0] + left[2], right[0] + right[2])
    y2 = max(left[1] + left[3], right[1] + right[3])
    return x1, y1, x2 - x1, y2 - y1, left[4]


def _clamp(value: float, lower: float, upper: float) -> float:
    return max(lower, min(upper, value))


__all__ = [
    "extract_colored_candle_points",
    "extract_monochrome_candle_points",
]
