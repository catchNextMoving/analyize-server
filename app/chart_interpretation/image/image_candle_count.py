from app.chart_interpretation.image.candle_detection import (
    has_sufficient_candle_mask,
    sparse_monochrome_foreground,
)
from app.chart_interpretation.image.candle_masks import (
    clean_monochrome_component_mask,
    remove_floating_ui_components,
)
from app.chart_interpretation.image.preprocessing import (
    _PROBE_WINDOW_SIZE,
    ImageCandlePreprocessing,
    _preprocessing,
)

_X_PROFILE_SMOOTHING_WIDTHS = (3, 5, 7, 9)
_X_PROFILE_THRESHOLD_RATIOS = (0.12, 0.15, 0.18, 0.20, 0.22, 0.25)
_X_PROFILE_MIN_PEAK_DISTANCE_DIVISOR = 130


def estimate_candle_count(
    cv2,
    np,
    image,
    *,
    preprocessing: ImageCandlePreprocessing | None = None,
) -> int | None:
    shared = _preprocessing(cv2, np, image, preprocessing)
    if (sequence := shared.candle_sequence()) is not None:
        return sequence.count
    if (sequence := shared.sparse_sequence()) is not None:
        return sequence.count
    return select_largest_candle_count_estimate(
        (
            _estimate_colored_candle_count(cv2, np, image, shared),
            _estimate_monochrome_candle_count(cv2, np, image, shared),
            _estimate_x_profile_candle_count(cv2, np, image, shared),
        )
    )


def select_largest_candle_count_estimate(
    estimates: tuple[int | None, ...],
) -> int | None:
    valid_estimates = [estimate for estimate in estimates if estimate is not None]
    return max(valid_estimates) if valid_estimates else None


def _estimate_colored_candle_count(
    cv2,
    np,
    image,
    preprocessing: ImageCandlePreprocessing,
) -> int | None:
    del np, image
    detection = preprocessing.color_detection(trim_indicator_band=False)
    if detection is None:
        return None
    return _estimate_component_count(
        cv2,
        detection.candle_mask,
        detection.crop_width,
        detection.crop_height,
        merge_gap_ratio=0.002,
    )


def _estimate_monochrome_candle_count(
    cv2,
    np,
    image,
    preprocessing: ImageCandlePreprocessing,
) -> int | None:
    region_detection = preprocessing.region_detection()
    y_start, y_end, x_start, x_end = region_detection.region.as_tuple()
    crop = image[y_start:y_end, x_start:x_end]
    if crop.size == 0:
        return None

    crop_height, crop_width = crop.shape[:2]
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    blurred = cv2.GaussianBlur(gray, (3, 3), 0)
    edges = cv2.Canny(blurred, 40, 120)
    dark_mask = cv2.inRange(gray, 0, 90)
    light_mask = cv2.inRange(gray, 165, 255)
    foreground_mask = sparse_monochrome_foreground(cv2, dark_mask, light_mask)
    candle_mask = cv2.bitwise_or(edges, foreground_mask)
    candle_mask = remove_floating_ui_components(cv2, np, candle_mask, dark_mask)
    candle_mask = clean_monochrome_component_mask(
        cv2,
        np,
        candle_mask,
        _PROBE_WINDOW_SIZE,
    )
    return _estimate_component_count(
        cv2,
        candle_mask,
        crop_width,
        crop_height,
        merge_gap_ratio=0.006,
    )


def _estimate_x_profile_candle_count(
    cv2,
    np,
    image,
    preprocessing: ImageCandlePreprocessing,
) -> int | None:
    del image
    detection = preprocessing.color_detection(trim_indicator_band=True)
    if detection is None or not has_sufficient_candle_mask(cv2, detection):
        return None

    profile = np.sum(detection.candle_mask > 0, axis=0).astype(float)
    peak_counts: list[int] = []
    for smoothing_width in _X_PROFILE_SMOOTHING_WIDTHS:
        smoothed = np.convolve(
            profile,
            np.ones(smoothing_width) / smoothing_width,
            mode="same",
        )
        max_density = float(smoothed.max())
        if max_density <= 0:
            continue
        for threshold_ratio in _X_PROFILE_THRESHOLD_RATIOS:
            peak_count = _count_x_density_peaks(
                smoothed,
                threshold=max_density * threshold_ratio,
                min_distance=max(
                    2,
                    int(detection.crop_width / _X_PROFILE_MIN_PEAK_DISTANCE_DIVISOR),
                ),
            )
            if peak_count >= 3:
                peak_counts.append(peak_count)

    if not peak_counts:
        return None
    peak_counts.sort()
    return peak_counts[len(peak_counts) // 2]


def _count_x_density_peaks(profile, threshold: float, min_distance: int) -> int:
    peaks: list[int] = []
    last_peak = -10_000
    for index in range(1, len(profile) - 1):
        if profile[index] < threshold:
            continue
        if profile[index] < profile[index - 1] or profile[index] < profile[index + 1]:
            continue
        if index - last_peak < min_distance:
            if peaks and profile[index] > profile[peaks[-1]]:
                peaks[-1] = index
                last_peak = index
            continue
        peaks.append(index)
        last_peak = index
    return len(peaks)


def _estimate_component_count(
    cv2,
    mask,
    width: int,
    height: int,
    merge_gap_ratio: float,
) -> int | None:
    component_count, _labels, stats, _ = cv2.connectedComponentsWithStats(
        mask,
        connectivity=8,
    )
    x_centers: list[float] = []
    min_height = max(4, int(height * 0.012))
    max_width = max(10, int(width * 0.045))
    for label in range(1, component_count):
        x, y, component_width, component_height, area = stats[label]
        if area < 4 or component_height < min_height:
            continue
        if component_width > max_width and component_height < height * 0.20:
            continue
        if y < height * 0.01 or y + component_height > height * 0.99:
            continue
        x_centers.append(float(x + (component_width / 2)))

    merged_count = merged_x_position_count(
        sorted(x_centers),
        width,
        merge_gap_ratio=merge_gap_ratio,
    )
    return merged_count if merged_count >= 3 else None


def merged_x_position_count(
    x_positions: list[float],
    width: int,
    merge_gap_ratio: float = 0.006,
) -> int:
    if not x_positions:
        return 0
    merge_gap = max(2.0, width * merge_gap_ratio)
    count = 1
    previous = x_positions[0]
    for position in x_positions[1:]:
        if position - previous > merge_gap:
            count += 1
        previous = position
    return count
