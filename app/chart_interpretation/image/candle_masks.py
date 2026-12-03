from dataclasses import dataclass

_HORIZONTAL_OVERLAY_KERNEL_WIDTH_RATIO = 0.08
_HORIZONTAL_OVERLAY_MIN_KERNEL_WIDTH = 16
_HORIZONTAL_OVERLAY_DENSE_ROW_RATIO = 0.18
_HORIZONTAL_OVERLAY_ROW_PADDING = 6
_RIGHT_AXIS_HARD_TRIM_RATIO = 0.98
_BODY_ROW_PEAK_DENSITY_RATIO = 0.60


@dataclass(frozen=True)
class _ColorMaskCandidate:
    mask: object
    hue: float
    score: float


@dataclass(frozen=True)
class _ColorMaskSelection:
    masks: list
    polarity_hints: dict[int, bool]


@dataclass(frozen=True)
class _RawDetectedCandlePoint:
    x_position: float
    color_index: int
    wick_top: int
    wick_bottom: int
    body_top: int
    body_bottom: int
    body_ys: object
    vertical_span: float


def _detect_candle_color_masks(cv2, np, hsv, target_window_size: int):
    saturation_floor = 55
    value_floor = 45
    legacy_green_mask, legacy_red_mask = _legacy_candle_color_masks(
        cv2, np, hsv, 25, 25
    )
    green_score = _score_candle_color_mask(
        cv2, np, legacy_green_mask, target_window_size
    )
    red_score = _score_candle_color_mask(cv2, np, legacy_red_mask, target_window_size)
    # A red-dominated plot can have blue down candles. Require two strong
    # body populations before replacing the green mask in the existing palette.
    if red_score > 10 * green_score:
        blue = cv2.inRange(hsv, (96, saturation_floor, value_floor), (128, 255, 255))
        blue_score = _score_candle_color_mask(cv2, np, blue, target_window_size)
        if blue_score > max(100, 4 * green_score, red_score * 0.15):
            legacy_green_mask, green_score = blue, blue_score
    legacy_polarity_hints = _legacy_color_polarity_hints(np, hsv, legacy_green_mask)
    legacy_score = green_score + red_score
    if legacy_score > max(2000, hsv.shape[0] * 2):
        return _ColorMaskSelection(
            masks=[legacy_green_mask, legacy_red_mask],
            polarity_hints=legacy_polarity_hints,
        )

    foreground_mask = cv2.inRange(
        hsv,
        np.array([0, saturation_floor, value_floor]),
        np.array([179, 255, 255]),
    )
    peaks = _dominant_hue_peaks(np, hsv, foreground_mask, max_peaks=8)
    candidates: list[_ColorMaskCandidate] = []
    for hue in peaks:
        mask = _hue_band_mask(
            cv2,
            np,
            hsv,
            hue,
            radius=9,
            saturation_floor=saturation_floor,
            value_floor=value_floor,
        )
        score = _score_candle_color_mask(cv2, np, mask, target_window_size)
        if score > 0:
            candidates.append(
                _ColorMaskCandidate(mask=mask, hue=float(hue), score=float(score))
            )

    candidates = sorted(candidates, key=lambda candidate: candidate.score, reverse=True)
    selected: list[_ColorMaskCandidate] = []
    for candidate in candidates:
        if any(
            _hue_distance(candidate.hue, existing.hue) < 12 for existing in selected
        ):
            continue
        selected.append(candidate)
        if len(selected) >= 2:
            break

    if len(selected) >= 2:
        return _ColorMaskSelection(
            masks=[candidate.mask.copy() for candidate in selected],
            polarity_hints={},
        )

    return _ColorMaskSelection(
        masks=[legacy_green_mask, legacy_red_mask],
        polarity_hints=legacy_polarity_hints,
    )


def _legacy_color_polarity_hints(np, hsv, first_mask) -> dict[int, bool]:
    first_hues = hsv[:, :, 0][first_mask > 0]
    if len(first_hues) > 0 and float(np.median(first_hues)) >= 80:
        # Korean stock charts commonly use blue for falling candles and red
        # for rising candles. The first legacy band spans both green and blue,
        # so its actual hue decides which convention is present.
        return {0: False, 1: True}
    return {0: True, 1: False}


def _dominant_hue_peaks(np, hsv, foreground_mask, *, max_peaks: int) -> list[int]:
    hue_values = hsv[:, :, 0][foreground_mask > 0]
    if len(hue_values) == 0:
        return []
    histogram = np.bincount(hue_values.astype(np.int32), minlength=180).astype(float)
    peaks: list[int] = []
    suppression_radius = 9
    min_count = max(24, int(len(hue_values) * 0.015))
    for _ in range(max_peaks):
        hue = int(np.argmax(histogram))
        if histogram[hue] < min_count:
            break
        peaks.append(hue)
        for offset in range(-suppression_radius, suppression_radius + 1):
            histogram[(hue + offset) % 180] = 0
    return peaks


def _hue_band_mask(
    cv2, np, hsv, hue: int, *, radius: int, saturation_floor: int, value_floor: int
):
    lower = (hue - radius) % 180
    upper = (hue + radius) % 180
    if lower <= upper:
        return cv2.inRange(
            hsv,
            np.array([lower, saturation_floor, value_floor]),
            np.array([upper, 255, 255]),
        )
    low_mask = cv2.inRange(
        hsv,
        np.array([0, saturation_floor, value_floor]),
        np.array([upper, 255, 255]),
    )
    high_mask = cv2.inRange(
        hsv,
        np.array([lower, saturation_floor, value_floor]),
        np.array([179, 255, 255]),
    )
    return cv2.bitwise_or(low_mask, high_mask)


def _score_candle_color_mask(cv2, np, mask, target_window_size: int) -> float:
    component_count, _labels, stats, _ = cv2.connectedComponentsWithStats(
        mask, connectivity=8
    )
    max_component_width = max(8, mask.shape[1] // max(8, target_window_size // 2))
    min_component_height = max(4, int(mask.shape[0] * 0.012))
    score = 0.0
    for label in range(1, component_count):
        _x, _y, width, height, area = stats[label]
        if area < 4 or height < min_component_height:
            continue
        density = area / max(1, width * height)
        vertical_like = width <= max_component_width * 2 and height >= width * 0.8
        if not vertical_like:
            continue
        score += float(area) * (1.0 + min(1.0, density))
    return score


def _legacy_candle_color_masks(cv2, np, hsv, saturation_floor: int, value_floor: int):
    green_mask = cv2.inRange(
        hsv, np.array([55, saturation_floor, value_floor]), np.array([95, 255, 255])
    )
    red_mask_low = cv2.inRange(
        hsv, np.array([0, saturation_floor, value_floor]), np.array([15, 255, 255])
    )
    red_mask_high = cv2.inRange(
        hsv, np.array([155, saturation_floor, value_floor]), np.array([179, 255, 255])
    )
    red_mask = cv2.bitwise_or(red_mask_low, red_mask_high)
    return green_mask, red_mask


def _combine_masks(cv2, np, masks, height: int, width: int):
    combined = np.zeros((height, width), dtype=np.uint8)
    for mask in masks:
        combined = cv2.bitwise_or(combined, mask)
    return combined


def _infer_color_polarities(
    raw_points: list[_RawDetectedCandlePoint],
    crop_height: int,
    polarity_hints: dict[int, bool],
) -> dict[int, bool]:
    color_indices = sorted({point.color_index for point in raw_points})
    if not color_indices:
        return {}
    if all(color_index in polarity_hints for color_index in color_indices):
        return dict(polarity_hints)
    if len(color_indices) > 4:
        color_indices = color_indices[:4]

    best_mapping: dict[int, bool] = {color_index: True for color_index in color_indices}
    best_score: float | None = None
    for bit_mask in range(1 << len(color_indices)):
        mapping = {
            color_index: bool(bit_mask & (1 << index))
            for index, color_index in enumerate(color_indices)
        }
        prices = [
            _raw_point_price_level(
                point, crop_height, mapping.get(point.color_index, True)
            )
            for point in raw_points
        ]
        score = _price_series_roughness(prices)
        if best_score is None or score < best_score:
            best_score = score
            best_mapping = mapping
    return best_mapping


def _raw_point_price_level(
    point: _RawDetectedCandlePoint, crop_height: int, is_bullish: bool
) -> float:
    close_y = point.body_top if is_bullish else point.body_bottom
    return 1.0 - (close_y / max(1, crop_height - 1))


def _price_series_roughness(prices: list[float]) -> float:
    if len(prices) < 2:
        return 0.0
    first_difference = sum(
        abs(prices[index] - prices[index - 1]) for index in range(1, len(prices))
    )
    second_difference = sum(
        abs(prices[index + 1] - (2 * prices[index]) + prices[index - 1])
        for index in range(1, len(prices) - 1)
    )
    return first_difference + (0.75 * second_difference)


def _hue_distance(left: float, right: float) -> float:
    distance = abs(left - right)
    return min(distance, 180 - distance)


def _clean_candle_component_mask(cv2, np, mask, target_window_size: int):
    return _remove_overlay_components(
        cv2,
        np,
        mask,
        target_window_size,
        trim_right_axis=True,
        min_area=max(8, int(mask.shape[0] * 0.018)),
    )


def _clean_monochrome_component_mask(cv2, np, mask, target_window_size: int):
    return _remove_overlay_components(
        cv2,
        np,
        mask,
        target_window_size,
        trim_right_axis=False,
        min_area=2,
    )


def _remove_floating_ui_components(cv2, np, candle_mask, dark_mask):
    component_count, _labels, stats, _ = cv2.connectedComponentsWithStats(
        dark_mask, connectivity=8
    )
    height, width = dark_mask.shape[:2]
    candidates: list[tuple[int, int, int, int]] = []
    for label in range(1, component_count):
        x, y, component_width, component_height, area = stats[label]
        if component_width < width * 0.04 or component_width > width * 0.16:
            continue
        if component_height < height * 0.04 or component_height > height * 0.16:
            continue
        aspect_ratio = component_width / max(1, component_height)
        density = area / max(1, component_width * component_height)
        if not 0.65 <= aspect_ratio <= 1.45 or density < 0.42:
            continue
        candidates.append((int(x), int(y), int(component_width), int(component_height)))

    grouped_indices: set[int] = set()
    for index, candidate in enumerate(candidates):
        candidate_center_x = candidate[0] + (candidate[2] / 2)
        for other_index, other in enumerate(candidates):
            if index == other_index:
                continue
            other_center_x = other[0] + (other[2] / 2)
            horizontal_gap = abs(candidate_center_x - other_center_x)
            vertical_gap = abs(
                (candidate[1] + candidate[3] / 2) - (other[1] + other[3] / 2)
            )
            if (
                horizontal_gap <= max(candidate[2], other[2]) * 0.55
                and vertical_gap <= max(candidate[3], other[3]) * 2.2
            ):
                grouped_indices.update({index, other_index})

    if not grouped_indices:
        return candle_mask
    cleaned = candle_mask.copy()
    padding = max(2, int(min(height, width) * 0.004))
    for index in grouped_indices:
        x, y, component_width, component_height = candidates[index]
        x_start = max(0, x - padding)
        y_start = max(0, y - padding)
        x_end = min(width, x + component_width + padding)
        y_end = min(height, y + component_height + padding)
        cleaned[y_start:y_end, x_start:x_end] = 0
    return cleaned


def _remove_overlay_components(
    cv2,
    np,
    mask,
    target_window_size: int,
    *,
    trim_right_axis: bool,
    min_area: int,
):
    component_count, labels, stats, _ = cv2.connectedComponentsWithStats(
        mask, connectivity=8
    )
    cleaned = np.zeros_like(mask)
    max_component_width = max(8, mask.shape[1] // max(8, target_window_size // 2))
    for label in range(1, component_count):
        x, _y, width, height, area = stats[label]
        if area < min_area:
            continue
        if trim_right_axis and x > mask.shape[1] * _RIGHT_AXIS_HARD_TRIM_RATIO:
            continue
        component_density = area / max(1, width * height)
        if width > max_component_width and component_density < 0.22:
            continue
        if (
            width > max_component_width * 2
            and component_density < 0.30
            and width > height
        ):
            continue
        if height <= 3 and width > height * 2:
            continue
        if (
            height <= 10
            and width >= max(12, max_component_width // 2)
            and width > height * 3
        ):
            continue
        if width > max_component_width and width > height * 2:
            continue
        if x == 0 and width > max_component_width:
            continue
        cleaned[labels == label] = 255
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (1, 2))
    return cv2.morphologyEx(cleaned, cv2.MORPH_OPEN, kernel)


def _remove_horizontal_overlay_lines(cv2, np, mask):
    if mask.size == 0:
        return mask
    cleaned = mask.copy()
    height, width = mask.shape[:2]
    horizontal_kernel_width = max(
        _HORIZONTAL_OVERLAY_MIN_KERNEL_WIDTH,
        int(width * _HORIZONTAL_OVERLAY_KERNEL_WIDTH_RATIO),
    )
    horizontal_kernel = cv2.getStructuringElement(
        cv2.MORPH_RECT, (horizontal_kernel_width, 1)
    )
    horizontal_segments = cv2.morphologyEx(mask, cv2.MORPH_OPEN, horizontal_kernel)
    if cv2.countNonZero(horizontal_segments) > 0:
        removal_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3))
        horizontal_segments = cv2.dilate(
            horizontal_segments, removal_kernel, iterations=1
        )
        cleaned[horizontal_segments > 0] = 0

    row_counts = np.sum(mask > 0, axis=1)
    dense_rows = np.where(row_counts > width * _HORIZONTAL_OVERLAY_DENSE_ROW_RATIO)[0]
    if len(dense_rows) == 0:
        return cleaned

    for row in dense_rows:
        y_start = max(0, int(row) - _HORIZONTAL_OVERLAY_ROW_PADDING)
        y_end = min(height, int(row) + _HORIZONTAL_OVERLAY_ROW_PADDING + 1)
        cleaned[y_start:y_end, :] = 0
    return cleaned


def _dominant_body_bounds(np, dominant_mask, fallback_ys) -> tuple[int, int]:
    row_counts = np.sum(dominant_mask > 0, axis=1)
    positive_counts = row_counts[row_counts > 0]
    if len(positive_counts) < 2:
        return int(np.percentile(fallback_ys, 10)), int(np.percentile(fallback_ys, 90))

    dense_threshold = max(
        2,
        int(np.ceil(float(np.percentile(positive_counts, 65)))),
        int(np.ceil(float(np.max(positive_counts)) * _BODY_ROW_PEAK_DENSITY_RATIO)),
    )
    dense_rows = np.where(row_counts >= dense_threshold)[0]
    if len(dense_rows) < 2:
        return int(np.percentile(fallback_ys, 10)), int(np.percentile(fallback_ys, 90))

    segments: list[list[int]] = []
    current_segment = [int(dense_rows[0])]
    for row in dense_rows[1:]:
        row = int(row)
        if row == current_segment[-1] + 1:
            current_segment.append(row)
        else:
            segments.append(current_segment)
            current_segment = [row]
    segments.append(current_segment)

    best_segment = max(
        segments,
        key=lambda segment: (
            sum(int(row_counts[row]) for row in segment),
            len(segment),
        ),
    )
    if len(best_segment) < 2:
        return int(np.percentile(fallback_ys, 10)), int(np.percentile(fallback_ys, 90))
    return min(best_segment), max(best_segment)


def _dominant_close_y(
    body_top: int,
    body_bottom: int,
    is_bullish: bool,
) -> int:
    return body_top if is_bullish else body_bottom


# Package-level API used by image detection strategies. Implementation helpers
# stay private so callers depend on this explicit surface.
ColorMaskSelection = _ColorMaskSelection
RawDetectedCandlePoint = _RawDetectedCandlePoint
clean_candle_component_mask = _clean_candle_component_mask
clean_monochrome_component_mask = _clean_monochrome_component_mask
combine_masks = _combine_masks
detect_candle_color_masks = _detect_candle_color_masks
dominant_hue_peaks = _dominant_hue_peaks
hue_band_mask = _hue_band_mask
dominant_body_bounds = _dominant_body_bounds
dominant_close_y = _dominant_close_y
infer_color_polarities = _infer_color_polarities
legacy_color_polarity_hints = _legacy_color_polarity_hints
remove_floating_ui_components = _remove_floating_ui_components
remove_horizontal_overlay_lines = _remove_horizontal_overlay_lines
remove_overlay_components = _remove_overlay_components

__all__ = [
    "ColorMaskSelection",
    "RawDetectedCandlePoint",
    "clean_candle_component_mask",
    "clean_monochrome_component_mask",
    "combine_masks",
    "detect_candle_color_masks",
    "dominant_hue_peaks",
    "hue_band_mask",
    "dominant_body_bounds",
    "dominant_close_y",
    "infer_color_polarities",
    "legacy_color_polarity_hints",
    "remove_floating_ui_components",
    "remove_horizontal_overlay_lines",
    "remove_overlay_components",
]
