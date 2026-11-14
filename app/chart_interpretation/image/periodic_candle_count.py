from dataclasses import dataclass
from statistics import median

from app.chart_interpretation.image.candle_detection import (
    ColorCandleDetection,
)
from app.chart_interpretation.image.preprocessing import (
    _PROBE_WINDOW_SIZE,
    ImageCandlePreprocessing,
    _preprocessing,
    estimate_visible_candle_x_range,
)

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


def estimate_periodic_candle_count(
    cv2,
    np,
    image,
    *,
    expected_count: int | None,
    pixel_count_estimate: int | None = None,
    preprocessing: ImageCandlePreprocessing | None = None,
) -> int | None:
    if expected_count is None and pixel_count_estimate is None: return None  # fmt: skip # noqa: E701
    shared = _preprocessing(cv2, np, image, preprocessing)
    if (sequence := shared.candle_sequence()) is not None: return sequence.count  # fmt: skip # noqa: E701
    if (sequence := shared.sparse_sequence()) is not None: return sequence.count  # fmt: skip # noqa: E701
    region_detection = shared.region_detection()
    y_start, y_end, x_start, x_end = region_detection.region.as_tuple()
    crop = image[y_start:y_end, x_start:x_end]
    if crop.size == 0: return None  # fmt: skip # noqa: E701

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
        if paired_edge_count is not None: return paired_edge_count  # fmt: skip # noqa: E701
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
    if expected_count <= 0: return None  # fmt: skip # noqa: E701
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
    if not candidates: return None  # fmt: skip # noqa: E701
    return max(candidates, key=lambda item: (item[0], -item[1]))[1]


def periodic_count_from_edge_profile(
    np,
    profile,
    *,
    visible_width: float,
    expected_count: int,
    expected_confidence: float = 1.0,
) -> int | None:
    if expected_count <= 0: return None  # fmt: skip # noqa: E701
    candidates = _periodic_count_candidates(np, profile, visible_width)
    if not candidates: return None  # fmt: skip # noqa: E701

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
    if minimum_count <= 0 or maximum_count < minimum_count: return None  # fmt: skip # noqa: E701
    candidates = [
        (prominence, count)
        for prominence, count in _periodic_count_candidates(
            np,
            profile,
            visible_width,
        )
        if minimum_count <= count <= maximum_count
    ]
    if not candidates: return None  # fmt: skip # noqa: E701
    return max(candidates, key=lambda item: (item[0], -item[1]))[1]


def _periodic_count_candidates(
    np,
    profile,
    visible_width: float,
) -> list[tuple[float, int]]:
    if len(profile) < 16: return []  # fmt: skip # noqa: E701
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
    if not candidate_indices: return []  # fmt: skip # noqa: E701
    baseline = float(np.median(spectrum[candidate_indices]))
    if baseline <= 0: return []  # fmt: skip # noqa: E701

    candidates: list[tuple[float, int]] = []
    for index in candidate_indices:
        prominence = float(spectrum[index]) / baseline
        if prominence < 2.5: continue  # fmt: skip # noqa: E701
        period = 1.0 / float(frequencies[index])
        count = max(1, round(visible_width / period) + 1)
        candidates.append((prominence, count))
    return candidates


def _physical_candle_count_estimate(
    np,
    detection: ColorCandleDetection | None,
    visible_width: float,
) -> PhysicalCandleCountEstimate | None:
    if detection is None or visible_width <= 0: return None  # fmt: skip # noqa: E701
    column_profile = np.sum(detection.candle_mask > 0, axis=0)
    occupied_columns = np.where(column_profile >= 2)[0]
    if len(occupied_columns) < 3: return None  # fmt: skip # noqa: E701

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
    if len(narrow_runs) < 3: return None  # fmt: skip # noqa: E701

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
    if typical_body_width <= 0: return None  # fmt: skip # noqa: E701
    return PhysicalCandleCountEstimate(
        count=max(1, round(visible_width / typical_body_width) + 1),
        confidence=_BODY_WIDTH_FALLBACK_CONFIDENCE,
    )
