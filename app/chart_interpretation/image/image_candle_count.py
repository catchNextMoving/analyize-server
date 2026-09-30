from dataclasses import dataclass
from statistics import median

from app.chart_interpretation.image.candle_detection import (
    ColorCandleDetection,
    has_sufficient_candle_mask,
    prepare_color_candle_detection,
    sparse_monochrome_foreground,
)
from app.chart_interpretation.image.candle_masks import (
    clean_monochrome_component_mask,
    remove_floating_ui_components,
)
from app.chart_interpretation.image.candle_sequence import (
    CandleSequence,
    detect_candle_sequence,
)
from app.chart_interpretation.image.chart_region import (
    ChartRegionDetection,
    detect_chart_region,
)
from app.chart_interpretation.image.sparse_candles import (
    SparseCandleSequence,
    detect_sparse_candle_sequence,
)

_PROBE_WINDOW_SIZE = 48
_X_PROFILE_SMOOTHING_WIDTHS = (3, 5, 7, 9)
_X_PROFILE_THRESHOLD_RATIOS = (0.12, 0.15, 0.18, 0.20, 0.22, 0.25)
_X_PROFILE_MIN_PEAK_DISTANCE_DIVISOR = 130
_PHYSICAL_PERIODIC_MAX_RELATIVE_ERROR = 0.20
_PAIRED_EDGE_MAX_RELATIVE_ERROR = 0.30
_PAIRED_EDGE_MIN_COUNT_MULTIPLIER = 1.5
_CENTER_PITCH_MIN_RUN_COUNT = 8
_CENTER_PITCH_MIN_COVERAGE_RATIO = 0.35
_CENTER_PITCH_MAX_GAP_DEVIATION = 0.30
_BODY_WIDTH_FALLBACK_CONFIDENCE = 0.30


@dataclass(frozen=True)
class PhysicalCandleCountEstimate:
    count: int
    confidence: float


class ImageCandlePreprocessing:
    """Lazy per-decoded-image cache for shared candle-count preprocessing."""

    def __init__(self, cv2, np, image) -> None:
        self.cv2 = cv2
        self.np = np
        self.image = image
        self._region_detection: ChartRegionDetection | None = None
        self._color_detections: dict[bool, ColorCandleDetection | None] = {}
        self._sparse_sequence: SparseCandleSequence | None = None
        self._sparse_sequence_checked = False
        self._candle_sequence: CandleSequence | None = None
        self._candle_sequence_checked = False

    def candle_sequence(self) -> CandleSequence | None:
        if not self._candle_sequence_checked:
            self._candle_sequence_checked = True
            region = self.region_detection().region
            bounds = _legacy_visible_candle_x_range(
                self.cv2, self.np, self.image, preprocessing=self
            )
            if bounds is not None:
                self._candle_sequence = detect_candle_sequence(
                    self.cv2,
                    self.np,
                    self.image[
                        region.y_start : region.y_end, region.x_start : region.x_end
                    ],
                    (bounds[0] - region.x_start, bounds[1] - region.x_start),
                )
        return self._candle_sequence

    def sparse_sequence(self) -> SparseCandleSequence | None:
        if not self._sparse_sequence_checked:
            y0, y1, x0, x1 = self.region_detection().region.as_tuple()
            self._sparse_sequence = detect_sparse_candle_sequence(
                self.cv2, self.np, self.image[y0:y1, x0:x1]
            )
            self._sparse_sequence_checked = True
        return self._sparse_sequence

    def region_detection(self) -> ChartRegionDetection:
        if self._region_detection is None:
            self._region_detection = detect_chart_region(
                self.cv2,
                self.np,
                self.image,
                _PROBE_WINDOW_SIZE,
            )
        return self._region_detection

    def color_detection(
        self,
        *,
        trim_indicator_band: bool,
    ) -> ColorCandleDetection | None:
        if trim_indicator_band not in self._color_detections:
            self._color_detections[trim_indicator_band] = (
                prepare_color_candle_detection(
                    self.cv2,
                    self.np,
                    self.image,
                    _PROBE_WINDOW_SIZE,
                    trim_indicator_band=trim_indicator_band,
                    region_detection=self.region_detection(),
                )
            )
        return self._color_detections[trim_indicator_band]


def _preprocessing(
    cv2,
    np,
    image,
    preprocessing: ImageCandlePreprocessing | None,
) -> ImageCandlePreprocessing:
    return preprocessing or ImageCandlePreprocessing(cv2, np, image)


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


def estimate_periodic_candle_count(
    cv2,
    np,
    image,
    *,
    expected_count: int | None,
    pixel_count_estimate: int | None = None,
    preprocessing: ImageCandlePreprocessing | None = None,
) -> int | None:
    if expected_count is None and pixel_count_estimate is None:
        return None
    shared = _preprocessing(cv2, np, image, preprocessing)
    if (sequence := shared.candle_sequence()) is not None:
        return sequence.count
    if (sequence := shared.sparse_sequence()) is not None:
        return sequence.count
    region_detection = shared.region_detection()
    y_start, y_end, x_start, x_end = region_detection.region.as_tuple()
    crop = image[y_start:y_end, x_start:x_end]
    if crop.size == 0:
        return None

    crop_height, crop_width = crop.shape[:2]
    vertical_margin = max(1, int(crop_height * 0.05))
    price_crop = crop[
        vertical_margin : max(vertical_margin + 1, crop_height - vertical_margin),
        :,
    ]
    gray = cv2.cvtColor(price_crop, cv2.COLOR_BGR2GRAY)
    vertical_edge_energy = np.sum(
        np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)),
        axis=0,
    ).astype(float)
    candle_x_range = estimate_visible_candle_x_range(
        cv2,
        np,
        image,
        preprocessing=shared,
    )
    visible_width = (
        candle_x_range[1] - candle_x_range[0]
        if candle_x_range is not None
        else float(crop_width)
    )
    if expected_count is not None:
        return periodic_count_from_edge_profile(
            np,
            vertical_edge_energy,
            visible_width=max(1.0, visible_width),
            expected_count=expected_count,
        )
    assert pixel_count_estimate is not None
    physical_count = _physical_candle_count_estimate(
        np,
        shared.color_detection(trim_indicator_band=True),
        visible_width,
    )
    if physical_count is not None:
        paired_edge_count = paired_edge_candle_count_from_edge_profile(
            np,
            vertical_edge_energy,
            visible_width=max(1.0, visible_width),
            expected_count=physical_count.count,
            expected_confidence=physical_count.confidence,
        )
        if paired_edge_count is not None:
            return paired_edge_count
        physical_periodic_count = periodic_count_from_edge_profile(
            np,
            vertical_edge_energy,
            visible_width=max(1.0, visible_width),
            expected_count=physical_count.count,
            expected_confidence=physical_count.confidence,
        )
        if (
            physical_periodic_count is not None
            and abs(physical_periodic_count - physical_count.count)
            / physical_count.count
            <= _PHYSICAL_PERIODIC_MAX_RELATIVE_ERROR
        ):
            return physical_periodic_count
    minimum_count = max(pixel_count_estimate + 1, round(pixel_count_estimate * 1.5))
    maximum_count = max(minimum_count, round(pixel_count_estimate * 3.0))
    return bounded_periodic_count_from_edge_profile(
        np,
        vertical_edge_energy,
        visible_width=max(1.0, visible_width),
        minimum_count=minimum_count,
        maximum_count=maximum_count,
    )


def paired_edge_candle_count_from_edge_profile(
    np,
    profile,
    *,
    visible_width: float,
    expected_count: int,
    expected_confidence: float = 1.0,
) -> int | None:
    if expected_count <= 0:
        return None
    candidates: list[tuple[float, int]] = []
    for prominence, edge_count in _periodic_count_candidates(
        np,
        profile,
        visible_width,
    ):
        candle_count = max(1, round(edge_count / 2))
        relative_error = abs(candle_count - expected_count) / expected_count
        if (
            edge_count >= expected_count * _PAIRED_EDGE_MIN_COUNT_MULTIPLIER
            and relative_error <= _PAIRED_EDGE_MAX_RELATIVE_ERROR
        ):
            mismatch_weight = 2.0 + 3.0 * max(
                0.0,
                min(1.0, expected_confidence),
            )
            score = prominence / (1.0 + relative_error * mismatch_weight)
            candidates.append((score, candle_count))
    if not candidates:
        return None
    return max(candidates, key=lambda item: (item[0], -item[1]))[1]


def periodic_count_from_edge_profile(
    np,
    profile,
    *,
    visible_width: float,
    expected_count: int,
    expected_confidence: float = 1.0,
) -> int | None:
    if expected_count <= 0:
        return None
    candidates = _periodic_count_candidates(np, profile, visible_width)
    if not candidates:
        return None

    best_count: int | None = None
    best_score = 0.0
    for prominence, count in candidates:
        relative_error = abs(count - expected_count) / expected_count
        mismatch_weight = 3.0 + 7.0 * max(
            0.0,
            min(1.0, expected_confidence),
        )
        score = prominence / (1.0 + relative_error * mismatch_weight)
        if score > best_score:
            best_score = score
            best_count = count
    return best_count


def bounded_periodic_count_from_edge_profile(
    np,
    profile,
    *,
    visible_width: float,
    minimum_count: int,
    maximum_count: int,
) -> int | None:
    if minimum_count <= 0 or maximum_count < minimum_count:
        return None
    candidates = [
        (prominence, count)
        for prominence, count in _periodic_count_candidates(
            np,
            profile,
            visible_width,
        )
        if minimum_count <= count <= maximum_count
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda item: (item[0], -item[1]))[1]


def _periodic_count_candidates(
    np,
    profile,
    visible_width: float,
) -> list[tuple[float, int]]:
    if len(profile) < 16:
        return []
    trend_width = max(9, int(round(len(profile) / 40)))
    if trend_width % 2 == 0:
        trend_width += 1
    trend = np.convolve(profile, np.ones(trend_width) / trend_width, mode="same")
    detrended = (profile - trend) * np.hanning(len(profile))
    spectrum = np.abs(np.fft.rfft(detrended))
    frequencies = np.fft.rfftfreq(len(profile))
    candidate_indices = [
        index
        for index in range(1, len(frequencies) - 1)
        if frequencies[index] > 0
        and 1.75 <= 1.0 / frequencies[index] <= min(64.0, len(profile) / 8)
        and spectrum[index] >= spectrum[index - 1]
        and spectrum[index] >= spectrum[index + 1]
    ]
    if not candidate_indices:
        return []
    baseline = float(np.median(spectrum[candidate_indices]))
    if baseline <= 0:
        return []

    candidates: list[tuple[float, int]] = []
    for index in candidate_indices:
        prominence = float(spectrum[index]) / baseline
        if prominence < 2.5:
            continue
        period = 1.0 / float(frequencies[index])
        count = max(1, round(visible_width / period) + 1)
        candidates.append((prominence, count))
    return candidates


def _physical_candle_count_estimate(
    np,
    detection: ColorCandleDetection | None,
    visible_width: float,
) -> PhysicalCandleCountEstimate | None:
    if detection is None or visible_width <= 0:
        return None
    column_profile = np.sum(detection.candle_mask > 0, axis=0)
    occupied_columns = np.where(column_profile >= 2)[0]
    if len(occupied_columns) < 3:
        return None

    runs: list[tuple[int, int]] = []
    run_start = int(occupied_columns[0])
    previous = run_start
    for column in occupied_columns[1:]:
        current = int(column)
        if current > previous + 1:
            runs.append((run_start, previous))
            run_start = current
        previous = current
    runs.append((run_start, previous))

    narrow_run_limit = max(
        4,
        int(round(detection.crop_width / (_PROBE_WINDOW_SIZE * 1.5))),
    )
    narrow_runs = [
        (left, right) for left, right in runs if right - left + 1 <= narrow_run_limit
    ]
    if len(narrow_runs) < 3:
        return None

    centers = [(left + right) / 2.0 for left, right in narrow_runs]
    center_gaps = [
        right - left for left, right in zip(centers, centers[1:], strict=False)
    ]
    if len(narrow_runs) >= _CENTER_PITCH_MIN_RUN_COUNT and center_gaps:
        center_pitch = float(median(center_gaps))
        coverage_ratio = (centers[-1] - centers[0]) / visible_width
        gap_deviations = [
            abs(gap - center_pitch) / center_pitch
            for gap in center_gaps
            if center_pitch > 0
        ]
        consistent_gap_ratio = (
            sum(
                deviation <= _CENTER_PITCH_MAX_GAP_DEVIATION
                for deviation in gap_deviations
            )
            / len(gap_deviations)
            if gap_deviations
            else 0.0
        )
        if center_pitch > 0 and coverage_ratio >= _CENTER_PITCH_MIN_COVERAGE_RATIO:
            confidence = min(
                1.0,
                0.45 + coverage_ratio * 0.30 + consistent_gap_ratio * 0.25,
            )
            return PhysicalCandleCountEstimate(
                count=max(1, round(visible_width / center_pitch) + 1),
                confidence=confidence,
            )

    typical_body_width = float(median(right - left + 1 for left, right in narrow_runs))
    if typical_body_width <= 0:
        return None
    return PhysicalCandleCountEstimate(
        count=max(1, round(visible_width / typical_body_width) + 1),
        confidence=_BODY_WIDTH_FALLBACK_CONFIDENCE,
    )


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


def estimate_visible_candle_x_range(
    cv2,
    np,
    image,
    *,
    preprocessing: ImageCandlePreprocessing | None = None,
) -> tuple[float, float] | None:
    shared = _preprocessing(cv2, np, image, preprocessing)
    if (sequence := shared.candle_sequence()) is not None:
        offset = shared.region_detection().region.x_start
        return offset + sequence.x_start, offset + sequence.x_start + (
            sequence.count - 1
        ) * sequence.pitch
    return _legacy_visible_candle_x_range(cv2, np, image, preprocessing=shared)


def _legacy_visible_candle_x_range(
    cv2,
    np,
    image,
    *,
    preprocessing: ImageCandlePreprocessing | None = None,
) -> tuple[float, float] | None:
    """Return absolute center positions of the first and last detected candles."""
    shared = _preprocessing(cv2, np, image, preprocessing)
    if (sequence := shared.sparse_sequence()) is not None:
        x_start = shared.region_detection().region.x_start
        return x_start + sequence.centers[0], x_start + sequence.centers[-1]
    detection = shared.color_detection(trim_indicator_band=True)
    if detection is None or not has_sufficient_candle_mask(cv2, detection):
        return None

    column_profile = np.sum(detection.candle_mask > 0, axis=0)
    occupied_columns = np.where(column_profile >= 2)[0]
    if len(occupied_columns) < 3:
        return None

    runs: list[tuple[int, int]] = []
    run_start = int(occupied_columns[0])
    previous = run_start
    for column in occupied_columns[1:]:
        current = int(column)
        if current > previous + 1:
            runs.append((run_start, previous))
            run_start = current
        previous = current
    runs.append((run_start, previous))

    min_run_width = max(
        1,
        int(round(detection.crop_width / (_PROBE_WINDOW_SIZE * 6))),
    )
    candle_runs = [
        (left, right) for left, right in runs if right - left + 1 >= min_run_width
    ]
    if len(candle_runs) < 3:
        return None

    run_widths = sorted(right - left + 1 for left, right in candle_runs)
    narrow_run_limit = max(
        4,
        int(round(detection.crop_width / (_PROBE_WINDOW_SIZE * 1.5))),
    )
    narrow_widths = [width for width in run_widths if width <= narrow_run_limit]
    typical_run_width = (
        narrow_widths[len(narrow_widths) // 2] if narrow_widths else narrow_run_limit
    )
    first_left, first_right = candle_runs[0]
    last_left, last_right = candle_runs[-1]
    return (
        detection.crop_x_start
        + edge_candle_run_center(
            first_left,
            first_right,
            typical_run_width,
            use_right_edge=False,
        ),
        detection.crop_x_start
        + edge_candle_run_center(
            last_left,
            last_right,
            typical_run_width,
            use_right_edge=True,
        ),
    )


def edge_candle_run_center(
    left: int,
    right: int,
    typical_run_width: int,
    *,
    use_right_edge: bool,
) -> float:
    run_width = right - left + 1
    if run_width <= typical_run_width * 2:
        return (left + right) / 2
    return float(right if use_right_edge else left)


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


__all__ = [
    "ImageCandlePreprocessing",
    "bounded_periodic_count_from_edge_profile",
    "edge_candle_run_center",
    "estimate_candle_count",
    "estimate_periodic_candle_count",
    "estimate_visible_candle_x_range",
    "merged_x_position_count",
    "periodic_count_from_edge_profile",
    "select_largest_candle_count_estimate",
]
