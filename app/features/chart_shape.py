from dataclasses import dataclass
from datetime import timedelta
from math import ceil

from app.domain.enums import WarningCode
from app.domain.models import Candle, CandleFeaturePoint
from app.features.candle_window import choose_window_size
from app.features.chart_region import ChartRegionDetection, detect_chart_region
from app.features.chart_metadata import ExtractedChartMetadata
from app.schemas.analysis import WarningMessage


_PROBE_WINDOW_SIZE = 48
_INDICATOR_BAND_HEIGHT_RATIO = 0.07
_MIN_CANDLE_MASK_DENSITY_RATIO = 0.0005
_SAMPLES_PER_TARGET_CANDLE = 3
_MIN_SHAPE_EXTRACTION_QUALITY = 0.35
_X_PROFILE_SMOOTHING_WIDTHS = (3, 5, 7, 9)
_X_PROFILE_THRESHOLD_RATIOS = (0.12, 0.15, 0.18, 0.20, 0.22, 0.25)
_X_PROFILE_MIN_PEAK_DISTANCE_DIVISOR = 130
_LOCAL_BODY_SAMPLE_HALF_WIDTH_MULTIPLIER = 1.5
_LOCAL_BODY_SLOT_HALF_WIDTH_RATIO = 0.6
_HORIZONTAL_OVERLAY_KERNEL_WIDTH_RATIO = 0.08
_HORIZONTAL_OVERLAY_MIN_KERNEL_WIDTH = 16
_HORIZONTAL_OVERLAY_DENSE_ROW_RATIO = 0.18
_HORIZONTAL_OVERLAY_ROW_PADDING = 6
_DOMINANT_VERTICAL_MIN_SPAN = 0.08
_DOMINANT_VERTICAL_AVERAGE_MULTIPLIER = 2.0
_EXTREME_PRICE_SPREAD_THRESHOLD = 0.18
_EXTREME_VERTICAL_SPAN_THRESHOLD = 0.35
_MIXED_EXTREME_PRICE_SPREAD_THRESHOLD = 0.12
_MIXED_EXTREME_VERTICAL_SPAN_THRESHOLD = 0.14
_BUCKET_SUPPORT_MAX_PRICE_GAP = 0.08
_BUCKET_ISOLATED_OUTLIER_MIN_GAP = 0.16
_BUCKET_BODY_SUPPORTED_RATIO = 0.25
_BUCKET_WICK_ONLY_RATIO = 0.12
_RIGHT_AXIS_HARD_TRIM_RATIO = 0.98


class ImageCandleExtractor:
    """Fallback extractor used only when DB OHLCV lookup misses.

    A production implementation should detect candle bodies/wicks from pixels.
    The base implementation intentionally returns no candles instead of
    fabricating price data.
    """

    def extract_candles(
        self,
        metadata: ExtractedChartMetadata,
        image_bytes: bytes | None,
        target_window_size: int,
    ) -> list[Candle]:
        del metadata, image_bytes, target_window_size
        return []


@dataclass(frozen=True)
class ImageExtractionQuality:
    chart_region_detected: bool = False
    candle_count_estimate: int | None = None
    body_detection_ratio: float = 0.0
    wick_detection_ratio: float = 0.0
    quality_score: float = 0.0


@dataclass(frozen=True)
class ImageShapeExtractionResult:
    points: list[CandleFeaturePoint]
    quality: ImageExtractionQuality
    warnings: list[WarningMessage]


@dataclass(frozen=True)
class _ImageShapePoint:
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
class _DetectedCandlePoint:
    x_position: float
    point: _ImageShapePoint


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
class _ColorCandleDetection:
    crop_height: int
    crop_width: int
    crop_x_start: int
    color_selection: _ColorMaskSelection
    color_masks: list
    candle_mask: object
    region_detection: ChartRegionDetection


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


@dataclass(frozen=True)
class _ShapePointExtraction:
    points: list[CandleFeaturePoint]
    direct_detection_count: int = 0
    evidence_count: int = 0
    wick_detection_count: int = 0
    region_confidence: float = 0.0


class ImageShapeExtractor:
    """Extracts normalized candle-shape points from pixels.

    The production OpenCV implementation should output normalized structural
    points, not fabricated absolute OHLCV prices. Those points can feed the
    same fixed-window embedding builder used by DB candles.
    """

    def extract_shape_points(
        self,
        metadata: ExtractedChartMetadata,
        image_bytes: bytes | None,
        target_window_size: int | None,
    ) -> ImageShapeExtractionResult:
        if not image_bytes:
            return _failed_shape_extraction("image bytes are missing")
        try:
            import cv2
            import numpy as np
        except Exception:
            return _failed_shape_extraction("OpenCV is not installed")

        image_array = np.frombuffer(image_bytes, dtype=np.uint8)
        image = cv2.imdecode(image_array, cv2.IMREAD_COLOR)
        if image is None:
            return _failed_shape_extraction("OpenCV could not decode image")

        pixel_candle_count_estimate = _estimate_candle_count(cv2, np, image)
        temporal_candle_count_estimate = _temporal_candle_count_estimate(metadata)
        periodic_candle_count_estimate = _estimate_periodic_candle_count(
            cv2,
            np,
            image,
            expected_count=temporal_candle_count_estimate,
        )
        candle_count_estimate = _resolve_candle_count_estimate(
            metadata,
            pixel_candle_count_estimate,
            periodic_candle_count_estimate,
            temporal_candle_count_estimate,
        )
        if target_window_size is None:
            target_window_size = (
                choose_window_size(candle_count_estimate)
                if candle_count_estimate is not None
                else None
            )
        target_window_size = target_window_size or _PROBE_WINDOW_SIZE

        extraction = _extract_binned_candle_points(cv2, np, image, target_window_size)
        if not extraction.points:
            extraction = _extract_colored_candle_points(cv2, np, image, target_window_size)
            extraction = _with_normalized_feature_points(extraction)
        if not extraction.points:
            extraction = _extract_monochrome_candle_points(cv2, np, image, target_window_size)
            extraction = _with_normalized_feature_points(extraction)
        points = extraction.points
        body_detection_ratio = min(
            1.0,
            extraction.direct_detection_count / max(1, target_window_size),
        )
        wick_detection_ratio = min(
            1.0,
            extraction.wick_detection_count / max(1, extraction.evidence_count),
        )
        output_coverage_ratio = min(1.0, len(points) / max(1, target_window_size))
        quality_score = _clamp(
            (body_detection_ratio * 0.65)
            + (wick_detection_ratio * 0.15)
            + (extraction.region_confidence * 0.10)
            + (output_coverage_ratio * 0.10),
            0.0,
            1.0,
        )
        quality = ImageExtractionQuality(
            chart_region_detected=bool(points),
            candle_count_estimate=candle_count_estimate or len(points) or None,
            body_detection_ratio=body_detection_ratio,
            wick_detection_ratio=wick_detection_ratio,
            quality_score=quality_score,
        )
        if quality.quality_score < _MIN_SHAPE_EXTRACTION_QUALITY:
            return ImageShapeExtractionResult(
                points=points,
                quality=quality,
                warnings=[
                    WarningMessage(
                        code=WarningCode.IMAGE_CANDLE_EXTRACTION_FAILED,
                        message=f"image shape extraction quality is low: {quality.quality_score:.2f}",
                    )
                ],
            )
        return ImageShapeExtractionResult(
            points=points,
            quality=quality,
            warnings=[],
        )


def _estimate_candle_count(cv2, np, image) -> int | None:
    colored_count = _estimate_colored_candle_count(cv2, np, image)
    monochrome_count = _estimate_monochrome_candle_count(cv2, np, image)
    x_profile_count = _estimate_x_profile_candle_count(cv2, np, image)
    estimates = [
        estimate
        for estimate in (colored_count, monochrome_count, x_profile_count)
        if estimate is not None
    ]
    if not estimates:
        return None
    return max(estimates)


def _resolve_candle_count_estimate(
    metadata: ExtractedChartMetadata,
    pixel_candle_count_estimate: int | None,
    periodic_candle_count_estimate: int | None = None,
    temporal_candle_count_estimate: int | None = None,
) -> int | None:
    temporal_candle_count = (
        temporal_candle_count_estimate
        if temporal_candle_count_estimate is not None
        else _temporal_candle_count_estimate(metadata)
    )
    badge_count = metadata.candle_count_hint
    if badge_count is not None and _count_is_plausible(badge_count, temporal_candle_count):
        return badge_count
    if (
        periodic_candle_count_estimate is not None
        and _count_is_plausible(periodic_candle_count_estimate, temporal_candle_count)
    ):
        if temporal_candle_count is None:
            return periodic_candle_count_estimate
        return round(
            (periodic_candle_count_estimate * 0.65)
            + (temporal_candle_count * 0.35)
        )
    if temporal_candle_count is None:
        return pixel_candle_count_estimate
    if pixel_candle_count_estimate is None:
        return temporal_candle_count

    ratio = pixel_candle_count_estimate / max(1, temporal_candle_count)
    if 0.65 <= ratio <= 1.35:
        return round((temporal_candle_count * 0.65) + (pixel_candle_count_estimate * 0.35))
    return temporal_candle_count


def _estimate_periodic_candle_count(
    cv2,
    np,
    image,
    *,
    expected_count: int | None,
) -> int | None:
    if expected_count is None:
        return None
    region_detection = detect_chart_region(cv2, np, image, _PROBE_WINDOW_SIZE)
    y_start, y_end, x_start, x_end = region_detection.region.as_tuple()
    crop = image[y_start:y_end, x_start:x_end]
    if crop.size == 0:
        return None

    crop_height, crop_width = crop.shape[:2]
    vertical_margin = max(1, int(crop_height * 0.05))
    price_crop = crop[vertical_margin : max(vertical_margin + 1, crop_height - vertical_margin), :]
    gray = cv2.cvtColor(price_crop, cv2.COLOR_BGR2GRAY)
    vertical_edge_energy = np.sum(
        np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)),
        axis=0,
    ).astype(float)
    candle_x_range = _estimate_visible_candle_x_range(cv2, np, image)
    visible_width = (
        candle_x_range[1] - candle_x_range[0]
        if candle_x_range is not None
        else float(crop_width)
    )
    return _periodic_count_from_edge_profile(
        np,
        vertical_edge_energy,
        visible_width=max(1.0, visible_width),
        expected_count=expected_count,
    )


def _periodic_count_from_edge_profile(
    np,
    profile,
    *,
    visible_width: float,
    expected_count: int,
) -> int | None:
    if len(profile) < 16 or expected_count <= 0:
        return None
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
        return None
    baseline = float(np.median(spectrum[candidate_indices]))
    if baseline <= 0:
        return None

    best_count: int | None = None
    best_score = 0.0
    for index in candidate_indices:
        prominence = float(spectrum[index]) / baseline
        if prominence < 2.5:
            continue
        period = 1.0 / float(frequencies[index])
        count = max(1, round(visible_width / period) + 1)
        relative_error = abs(count - expected_count) / expected_count
        score = prominence / (1.0 + relative_error * 10.0)
        if score > best_score:
            best_score = score
            best_count = count
    return best_count


def _count_is_plausible(count: int, temporal_count: int | None) -> bool:
    if count <= 0:
        return False
    if temporal_count is None:
        return True
    ratio = count / max(1, temporal_count)
    return 0.65 <= ratio <= 1.35


def _temporal_candle_count_estimate(
    metadata: ExtractedChartMetadata,
) -> int | None:
    if metadata.interval is None or metadata.date_range is None:
        return None

    if metadata.date_range_is_inferred and len(metadata.visible_time_ticks) < 2:
        return None

    if metadata.interval.value == "1d" and metadata.asset_class != "crypto":
        return _inclusive_weekday_count(
            metadata.date_range.start_time,
            metadata.date_range.end_time,
        )

    interval_days = {
        "1d": 1,
        "3d": 3,
        "1w": 7,
    }.get(metadata.interval.value)
    if interval_days is None:
        # Wall-clock duration significantly overcounts intraday equity charts
        # because closed-market hours contain no candles.
        return None

    duration_seconds = (
        metadata.date_range.end_time - metadata.date_range.start_time
    ).total_seconds()
    if duration_seconds <= 0:
        return None
    duration_days = duration_seconds / (24 * 60 * 60)
    return max(1, ceil(duration_days / interval_days) + 1)


def _inclusive_weekday_count(start_time, end_time) -> int:
    start_date = start_time.date()
    end_date = end_time.date()
    if end_date < start_date:
        return 0
    return sum(
        1
        for offset in range((end_date - start_date).days + 1)
        if (start_date + timedelta(days=offset)).weekday() < 5
    )


def _estimate_colored_candle_count(cv2, np, image) -> int | None:
    detection = _prepare_color_candle_detection(
        cv2,
        np,
        image,
        _PROBE_WINDOW_SIZE,
        trim_indicator_band=False,
    )
    if detection is None:
        return None

    return _estimate_component_count(
        cv2,
        detection.candle_mask,
        detection.crop_width,
        detection.crop_height,
        merge_gap_ratio=0.002,
    )


def _estimate_monochrome_candle_count(cv2, np, image) -> int | None:
    region_detection = detect_chart_region(cv2, np, image, _PROBE_WINDOW_SIZE)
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
    foreground_mask = _sparse_monochrome_foreground(cv2, dark_mask, light_mask)
    candle_mask = cv2.bitwise_or(edges, foreground_mask)
    candle_mask = _remove_floating_ui_components(cv2, np, candle_mask, dark_mask)
    candle_mask = _clean_monochrome_component_mask(cv2, np, candle_mask, _PROBE_WINDOW_SIZE)
    return _estimate_component_count(cv2, candle_mask, crop_width, crop_height, merge_gap_ratio=0.006)


def _prepare_color_candle_detection(
    cv2,
    np,
    image,
    target_window_size: int,
    *,
    trim_indicator_band: bool,
) -> _ColorCandleDetection | None:
    region_detection = detect_chart_region(cv2, np, image, target_window_size)
    y_start, y_end, x_start, x_end = region_detection.region.as_tuple()
    if y_end <= y_start or x_end <= x_start:
        return None

    crop = image[y_start:y_end, x_start:x_end]
    crop_height, crop_width = crop.shape[:2]
    if crop_width <= 0 or crop_height <= 0:
        return None

    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    color_selection = _detect_candle_color_masks(cv2, np, hsv, target_window_size)
    color_masks = [mask.copy() for mask in color_selection.masks]
    if trim_indicator_band:
        indicator_band_height = int(crop_height * _INDICATOR_BAND_HEIGHT_RATIO)
        if indicator_band_height > 0:
            for mask in color_masks:
                mask[:indicator_band_height, :] = 0

    color_masks = [
        _clean_candle_component_mask(
            cv2,
            np,
            _remove_horizontal_overlay_lines(cv2, np, mask),
            target_window_size,
        )
        for mask in color_masks
    ]
    candle_mask = _combine_masks(cv2, np, color_masks, crop_height, crop_width)
    return _ColorCandleDetection(
        crop_height=crop_height,
        crop_width=crop_width,
        crop_x_start=x_start,
        color_selection=color_selection,
        color_masks=color_masks,
        candle_mask=candle_mask,
        region_detection=region_detection,
    )


def _estimate_x_profile_candle_count(cv2, np, image) -> int | None:
    detection = _prepare_color_candle_detection(
        cv2,
        np,
        image,
        _PROBE_WINDOW_SIZE,
        trim_indicator_band=True,
    )
    if detection is None:
        return None
    if cv2.countNonZero(detection.candle_mask) < max(
        16,
        detection.crop_width * detection.crop_height * _MIN_CANDLE_MASK_DENSITY_RATIO,
    ):
        return None

    profile = np.sum(detection.candle_mask > 0, axis=0).astype(float)
    peak_counts: list[int] = []
    for smoothing_width in _X_PROFILE_SMOOTHING_WIDTHS:
        smoothed = np.convolve(profile, np.ones(smoothing_width) / smoothing_width, mode="same")
        max_density = float(smoothed.max())
        if max_density <= 0:
            continue
        for threshold_ratio in _X_PROFILE_THRESHOLD_RATIOS:
            peak_count = _count_x_density_peaks(
                smoothed,
                threshold=max_density * threshold_ratio,
                min_distance=max(2, int(detection.crop_width / _X_PROFILE_MIN_PEAK_DISTANCE_DIVISOR)),
            )
            if peak_count >= 3:
                peak_counts.append(peak_count)

    if not peak_counts:
        return None
    peak_counts = sorted(peak_counts)
    return peak_counts[len(peak_counts) // 2]


def _estimate_visible_candle_x_range(cv2, np, image) -> tuple[float, float] | None:
    """Returns absolute center positions of the first and last detected candles."""
    detection = _prepare_color_candle_detection(
        cv2,
        np,
        image,
        _PROBE_WINDOW_SIZE,
        trim_indicator_band=True,
    )
    if detection is None:
        return None
    if cv2.countNonZero(detection.candle_mask) < max(
        16,
        detection.crop_width * detection.crop_height * _MIN_CANDLE_MASK_DENSITY_RATIO,
    ):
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

    min_run_width = max(1, int(round(detection.crop_width / (_PROBE_WINDOW_SIZE * 6))))
    candle_runs = [(left, right) for left, right in runs if right - left + 1 >= min_run_width]
    if len(candle_runs) < 3:
        return None

    run_widths = sorted(right - left + 1 for left, right in candle_runs)
    narrow_run_limit = max(4, int(round(detection.crop_width / (_PROBE_WINDOW_SIZE * 1.5))))
    narrow_widths = [width for width in run_widths if width <= narrow_run_limit]
    typical_run_width = narrow_widths[len(narrow_widths) // 2] if narrow_widths else narrow_run_limit
    first_left, first_right = candle_runs[0]
    last_left, last_right = candle_runs[-1]
    return (
        detection.crop_x_start
        + _edge_candle_run_center(first_left, first_right, typical_run_width, use_right_edge=False),
        detection.crop_x_start
        + _edge_candle_run_center(last_left, last_right, typical_run_width, use_right_edge=True),
    )


def _edge_candle_run_center(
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


def _estimate_component_count(cv2, mask, width: int, height: int, merge_gap_ratio: float) -> int | None:
    component_count, _labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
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

    merged_count = _merged_x_position_count(sorted(x_centers), width, merge_gap_ratio=merge_gap_ratio)
    return merged_count if merged_count >= 3 else None


def _merged_x_position_count(x_positions: list[float], width: int, merge_gap_ratio: float = 0.006) -> int:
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


def _extract_binned_candle_points(cv2, np, image, target_window_size: int) -> _ShapePointExtraction:
    detection = _prepare_color_candle_detection(
        cv2,
        np,
        image,
        target_window_size,
        trim_indicator_band=True,
    )
    if detection is None:
        return _ShapePointExtraction(points=[])

    crop_height = detection.crop_height
    crop_width = detection.crop_width
    color_masks = detection.color_masks
    candle_mask = detection.candle_mask
    sample_bin_count = max(target_window_size * _SAMPLES_PER_TARGET_CANDLE, target_window_size)
    bin_width = max(1, crop_width / sample_bin_count)
    raw_points: list[_RawDetectedCandlePoint] = []
    valid_count = 0
    for index in range(sample_bin_count):
        left = int(round(index * bin_width))
        right = int(round((index + 1) * bin_width))
        if right <= left:
            right = left + 1
        right = min(crop_width, right)
        mask_slice = candle_mask[:, left:right]
        ys, xs = np.where(mask_slice > 0)
        if len(ys) < 3:
            continue
        color_counts = [int(cv2.countNonZero(mask[:, left:right])) for mask in color_masks]
        color_index = max(range(len(color_counts)), key=lambda color_index: color_counts[color_index])
        body_left, body_right = _local_body_detection_bounds(
            left,
            right,
            crop_width,
            target_window_size,
        )
        dominant_mask = color_masks[color_index][:, body_left:body_right]
        body_ys, _ = np.where(dominant_mask > 0)
        if len(body_ys) < 2:
            body_ys = ys

        wick_top = int(np.min(ys))
        wick_bottom = int(np.max(ys))
        x_position = ((left + right) / 2) / max(1, crop_width - 1)
        body_top, body_bottom = _dominant_body_bounds(np, dominant_mask, body_ys)
        total_range = max(1, wick_bottom - wick_top)
        raw_points.append(
            _RawDetectedCandlePoint(
                x_position=float(x_position),
                color_index=int(color_index),
                wick_top=wick_top,
                wick_bottom=wick_bottom,
                body_top=body_top,
                body_bottom=body_bottom,
                body_ys=body_ys,
                vertical_span=_clamp(total_range / max(1, crop_height - 1), 0.0, 1.0),
            )
        )
        valid_count += 1

    if valid_count < max(3, target_window_size // 8):
        return _ShapePointExtraction(
            points=[],
            evidence_count=valid_count,
            region_confidence=detection.region_detection.confidence,
        )

    color_polarities = _infer_color_polarities(raw_points, crop_height, detection.color_selection.polarity_hints)
    valid_points: list[_DetectedCandlePoint] = []
    for raw_point in raw_points:
        is_bullish = color_polarities.get(raw_point.color_index, True)
        total_range = max(1, raw_point.wick_bottom - raw_point.wick_top)
        close_y = _dominant_close_y(
            raw_point.body_top,
            raw_point.body_bottom,
            is_bullish,
        )
        price_level = 1.0 - (close_y / max(1, crop_height - 1))
        signed_body_ratio = (raw_point.body_bottom - raw_point.body_top) / total_range
        if not is_bullish:
            signed_body_ratio *= -1

        valid_points.append(
            _DetectedCandlePoint(
                x_position=raw_point.x_position,
                point=_ImageShapePoint(
                    price_level=float(price_level),
                    signed_body_ratio=_clamp(float(signed_body_ratio), -1.0, 1.0),
                    upper_wick_ratio=_clamp((raw_point.body_top - raw_point.wick_top) / total_range, 0.0, 1.0),
                    lower_wick_ratio=_clamp((raw_point.wick_bottom - raw_point.body_bottom) / total_range, 0.0, 1.0),
                    vertical_span=raw_point.vertical_span,
                ),
            )
        )

    valid_points = _normalize_positioned_feature_x_range(valid_points)
    direct_bucket_count = len(
        {
            min(target_window_size - 1, int(point.x_position * target_window_size))
            for point in valid_points
        }
    )
    wick_detection_count = sum(
        1
        for point in valid_points
        if point.point.upper_wick_ratio > 0.02 or point.point.lower_wick_ratio > 0.02
    )
    shape_points = _bucket_positioned_feature_points(valid_points, target_window_size)
    shape_points = _smooth_isolated_shape_noise(shape_points)
    shape_points = _normalize_shape_price_levels(shape_points)
    return _ShapePointExtraction(
        points=[point.to_feature_point() for point in shape_points],
        direct_detection_count=direct_bucket_count,
        evidence_count=len(valid_points),
        wick_detection_count=wick_detection_count,
        region_confidence=detection.region_detection.confidence,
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


def _detect_candle_color_masks(cv2, np, hsv, target_window_size: int):
    saturation_floor = 55
    value_floor = 45
    legacy_green_mask, legacy_red_mask = _legacy_candle_color_masks(cv2, np, hsv, 25, 25)
    legacy_polarity_hints = _legacy_color_polarity_hints(np, hsv, legacy_green_mask)
    legacy_score = _score_candle_color_mask(cv2, np, legacy_green_mask, target_window_size)
    legacy_score += _score_candle_color_mask(cv2, np, legacy_red_mask, target_window_size)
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
        mask = _hue_band_mask(cv2, np, hsv, hue, radius=9, saturation_floor=saturation_floor, value_floor=value_floor)
        score = _score_candle_color_mask(cv2, np, mask, target_window_size)
        if score > 0:
            candidates.append(_ColorMaskCandidate(mask=mask, hue=float(hue), score=float(score)))

    candidates = sorted(candidates, key=lambda candidate: candidate.score, reverse=True)
    selected: list[_ColorMaskCandidate] = []
    for candidate in candidates:
        if any(_hue_distance(candidate.hue, existing.hue) < 12 for existing in selected):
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


def _hue_band_mask(cv2, np, hsv, hue: int, *, radius: int, saturation_floor: int, value_floor: int):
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
    component_count, _labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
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
    green_mask = cv2.inRange(hsv, np.array([55, saturation_floor, value_floor]), np.array([95, 255, 255]))
    red_mask_low = cv2.inRange(hsv, np.array([0, saturation_floor, value_floor]), np.array([15, 255, 255]))
    red_mask_high = cv2.inRange(hsv, np.array([155, saturation_floor, value_floor]), np.array([179, 255, 255]))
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
            _raw_point_price_level(point, crop_height, mapping.get(point.color_index, True))
            for point in raw_points
        ]
        score = _price_series_roughness(prices)
        if best_score is None or score < best_score:
            best_score = score
            best_mapping = mapping
    return best_mapping


def _raw_point_price_level(point: _RawDetectedCandlePoint, crop_height: int, is_bullish: bool) -> float:
    close_y = point.body_top if is_bullish else point.body_bottom
    return 1.0 - (close_y / max(1, crop_height - 1))


def _price_series_roughness(prices: list[float]) -> float:
    if len(prices) < 2:
        return 0.0
    first_difference = sum(
        abs(prices[index] - prices[index - 1])
        for index in range(1, len(prices))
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
    component_count, _labels, stats, _ = cv2.connectedComponentsWithStats(dark_mask, connectivity=8)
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
            vertical_gap = abs((candidate[1] + candidate[3] / 2) - (other[1] + other[3] / 2))
            if horizontal_gap <= max(candidate[2], other[2]) * 0.55 and vertical_gap <= max(
                candidate[3], other[3]
            ) * 2.2:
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
    component_count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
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
        if width > max_component_width * 2 and component_density < 0.30 and width > height:
            continue
        if height <= 3 and width > height * 2:
            continue
        if height <= 10 and width >= max(12, max_component_width // 2) and width > height * 3:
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
    horizontal_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (horizontal_kernel_width, 1))
    horizontal_segments = cv2.morphologyEx(mask, cv2.MORPH_OPEN, horizontal_kernel)
    if cv2.countNonZero(horizontal_segments) > 0:
        removal_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3))
        horizontal_segments = cv2.dilate(horizontal_segments, removal_kernel, iterations=1)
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

    dense_threshold = max(2, int(np.ceil(float(np.percentile(positive_counts, 65)))))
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
        key=lambda segment: (sum(int(row_counts[row]) for row in segment), len(segment)),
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


def _fill_missing_feature_points(points: list[CandleFeaturePoint | None]) -> list[CandleFeaturePoint]:
    valid_indices = [index for index, point in enumerate(points) if point is not None]
    if not valid_indices:
        return []
    filled: list[CandleFeaturePoint] = []
    for index, point in enumerate(points):
        if point is not None:
            filled.append(point)
            continue
        previous_indices = [valid_index for valid_index in valid_indices if valid_index < index]
        next_indices = [valid_index for valid_index in valid_indices if valid_index > index]
        if not previous_indices:
            filled.append(points[next_indices[0]])  # type: ignore[arg-type]
            continue
        if not next_indices:
            filled.append(points[previous_indices[-1]])  # type: ignore[arg-type]
            continue
        previous_index = previous_indices[-1]
        next_index = next_indices[0]
        previous_point = points[previous_index]
        next_point = points[next_index]
        assert previous_point is not None
        assert next_point is not None
        ratio = (index - previous_index) / (next_index - previous_index)
        filled.append(_interpolate_feature_point(previous_point, next_point, ratio))
    return filled


def _normalize_feature_price_levels(points: list[CandleFeaturePoint]) -> list[CandleFeaturePoint]:
    if not points:
        return []
    min_price = min(point.price_level for point in points)
    max_price = max(point.price_level for point in points)
    if max_price == min_price:
        normalized_prices = [0.5 for _ in points]
    else:
        normalized_prices = [
            (point.price_level - min_price) / (max_price - min_price)
            for point in points
        ]
    return [
        CandleFeaturePoint(
            price_level=float(normalized_price),
            signed_body_ratio=point.signed_body_ratio,
            upper_wick_ratio=point.upper_wick_ratio,
            lower_wick_ratio=point.lower_wick_ratio,
            volume_ratio=point.volume_ratio,
        )
        for point, normalized_price in zip(points, normalized_prices, strict=True)
    ]


def _with_normalized_feature_points(extraction: _ShapePointExtraction) -> _ShapePointExtraction:
    return _ShapePointExtraction(
        points=_normalize_feature_price_levels(extraction.points),
        direct_detection_count=extraction.direct_detection_count,
        evidence_count=extraction.evidence_count,
        wick_detection_count=extraction.wick_detection_count,
        region_confidence=extraction.region_confidence,
    )


def _normalize_shape_price_levels(points: list[_ImageShapePoint]) -> list[_ImageShapePoint]:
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
    normalized_prices = [_log_like_price_level(price) for price in normalized_prices]
    return [
        _ImageShapePoint(
            price_level=float(normalized_price),
            signed_body_ratio=point.signed_body_ratio,
            upper_wick_ratio=point.upper_wick_ratio,
            lower_wick_ratio=point.lower_wick_ratio,
            vertical_span=point.vertical_span,
        )
        for point, normalized_price in zip(points, normalized_prices, strict=True)
    ]


def _log_like_price_level(price_level: float) -> float:
    return _clamp(price_level, 0.0, 1.0) ** 0.58


def _smooth_isolated_shape_noise(points: list[_ImageShapePoint]) -> list[_ImageShapePoint]:
    if len(points) < 3:
        return points
    smoothed = list(points)
    for index in range(1, len(points) - 1):
        if index >= int(len(points) * 0.42):
            continue
        previous = points[index - 1]
        current = points[index]
        next_point = points[index + 1]
        if current.vertical_span > 0.32:
            continue

        neighbor_average = (previous.price_level + next_point.price_level) / 2
        local_peak = current.price_level > previous.price_level and current.price_level > next_point.price_level
        local_valley = current.price_level < previous.price_level and current.price_level < next_point.price_level
        neighbor_gap = abs(previous.price_level - next_point.price_level)
        isolated_move = abs(current.price_level - neighbor_average)
        if (local_peak or local_valley) and isolated_move > 0.055 and neighbor_gap < 0.16:
            smoothed[index] = _ImageShapePoint(
                price_level=neighbor_average,
                signed_body_ratio=(previous.signed_body_ratio + next_point.signed_body_ratio) / 2,
                upper_wick_ratio=(previous.upper_wick_ratio + next_point.upper_wick_ratio) / 2,
                lower_wick_ratio=(previous.lower_wick_ratio + next_point.lower_wick_ratio) / 2,
                vertical_span=(previous.vertical_span + next_point.vertical_span) / 2,
            )
    return smoothed


def _bucket_positioned_feature_points(
    positioned_points: list[_DetectedCandlePoint],
    target_window_size: int,
) -> list[_ImageShapePoint]:
    if not positioned_points:
        return []
    sorted_points = sorted(positioned_points, key=lambda item: item.x_position)
    if target_window_size <= 1:
        return [sorted_points[-1].point]
    if len(sorted_points) == 1:
        return [sorted_points[0].point for _ in range(target_window_size)]

    bucketed: list[_ImageShapePoint | None] = []
    previous_point: _ImageShapePoint | None = None
    for index in range(target_window_size):
        left_bound = index / target_window_size
        right_bound = (index + 1) / target_window_size if index < target_window_size - 1 else 1.000001
        bucket_points = [
            candidate.point
            for candidate in sorted_points
            if left_bound <= candidate.x_position < right_bound
        ]
        if not bucket_points:
            bucketed.append(None)
            continue

        bucket_points = _remove_isolated_bucket_price_outlier(bucket_points)
        prices = [point.price_level for point in bucket_points]
        vertical_spans = [point.vertical_span for point in bucket_points]
        price_spread = max(prices) - min(prices)
        max_vertical_span = max(vertical_spans)
        average_vertical_span = sum(vertical_spans) / len(vertical_spans)
        has_mixed_directions = any(point.signed_body_ratio > 0 for point in bucket_points) and any(
            point.signed_body_ratio < 0 for point in bucket_points
        )
        has_dominant_vertical_candle = (
            has_mixed_directions
            and max_vertical_span > _DOMINANT_VERTICAL_MIN_SPAN
            and max_vertical_span >= average_vertical_span * _DOMINANT_VERTICAL_AVERAGE_MULTIPLIER
        )
        should_preserve_extreme = (
            price_spread > _EXTREME_PRICE_SPREAD_THRESHOLD
            and max_vertical_span > _EXTREME_VERTICAL_SPAN_THRESHOLD
        ) or (
            price_spread > _MIXED_EXTREME_PRICE_SPREAD_THRESHOLD
            and max_vertical_span > _MIXED_EXTREME_VERTICAL_SPAN_THRESHOLD
            and has_mixed_directions
        )
        if has_dominant_vertical_candle:
            chosen = max(bucket_points, key=lambda point: point.vertical_span)
        elif should_preserve_extreme:
            reference = previous_point.price_level if previous_point else sum(prices) / len(prices)
            extreme_candidate = max(
                bucket_points,
                key=lambda point: abs(point.price_level - reference),
            )
            if extreme_candidate.vertical_span >= average_vertical_span * 1.35:
                chosen = extreme_candidate
            else:
                chosen = _mean_shape_point(bucket_points)
        else:
            chosen = _mean_shape_point(bucket_points)
        bucketed.append(chosen)
        previous_point = chosen

    return _fill_missing_shape_points(bucketed)


def _remove_isolated_bucket_price_outlier(
    points: list[_ImageShapePoint],
) -> list[_ImageShapePoint]:
    """Drops a lone close-price detection when the other samples agree.

    Each output candle is sampled from several narrow horizontal bins. JPEG
    ringing can occasionally turn a moving-average or antialiased UI pixel
    into one tall candle-colored component. The previous extreme-preservation
    rule then promoted that single component into a full-scale price jump.
    Keep genuine extremes that have repeated support, but ignore a lone high
    or low sample when the remaining edge pair forms a tight cluster.
    """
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
    positioned_points: list[_DetectedCandlePoint],
) -> list[_DetectedCandlePoint]:
    if len(positioned_points) <= 1:
        return positioned_points
    x_values = [candidate.x_position for candidate in positioned_points]
    x_min = min(x_values)
    x_max = max(x_values)
    if x_max == x_min:
        return [
            _DetectedCandlePoint(x_position=0.0, point=candidate.point)
            for candidate in positioned_points
        ]
    return [
        _DetectedCandlePoint(
            x_position=(candidate.x_position - x_min) / (x_max - x_min),
            point=candidate.point,
        )
        for candidate in positioned_points
    ]


def _fill_missing_shape_points(points: list[_ImageShapePoint | None]) -> list[_ImageShapePoint]:
    valid_indices = [index for index, point in enumerate(points) if point is not None]
    if not valid_indices:
        return []
    filled: list[_ImageShapePoint] = []
    for index, point in enumerate(points):
        if point is not None:
            filled.append(point)
            continue
        previous_indices = [valid_index for valid_index in valid_indices if valid_index < index]
        next_indices = [valid_index for valid_index in valid_indices if valid_index > index]
        if not previous_indices:
            filled.append(points[next_indices[0]])  # type: ignore[arg-type]
            continue
        if not next_indices:
            filled.append(points[previous_indices[-1]])  # type: ignore[arg-type]
            continue
        previous_index = previous_indices[-1]
        next_index = next_indices[0]
        previous_point = points[previous_index]
        next_point = points[next_index]
        assert previous_point is not None
        assert next_point is not None
        ratio = (index - previous_index) / (next_index - previous_index)
        filled.append(_interpolate_shape_point(previous_point, next_point, ratio))
    return filled


def _mean_shape_point(points: list[_ImageShapePoint]) -> _ImageShapePoint:
    count = len(points)
    return _ImageShapePoint(
        price_level=sum(point.price_level for point in points) / count,
        signed_body_ratio=sum(point.signed_body_ratio for point in points) / count,
        upper_wick_ratio=sum(point.upper_wick_ratio for point in points) / count,
        lower_wick_ratio=sum(point.lower_wick_ratio for point in points) / count,
        vertical_span=sum(point.vertical_span for point in points) / count,
    )


def _interpolate_feature_point(
    left: CandleFeaturePoint,
    right: CandleFeaturePoint,
    ratio: float,
) -> CandleFeaturePoint:
    return CandleFeaturePoint(
        price_level=_lerp(left.price_level, right.price_level, ratio),
        signed_body_ratio=_lerp(left.signed_body_ratio, right.signed_body_ratio, ratio),
        upper_wick_ratio=_lerp(left.upper_wick_ratio, right.upper_wick_ratio, ratio),
        lower_wick_ratio=_lerp(left.lower_wick_ratio, right.lower_wick_ratio, ratio),
    )


def _interpolate_shape_point(
    left: _ImageShapePoint,
    right: _ImageShapePoint,
    ratio: float,
) -> _ImageShapePoint:
    return _ImageShapePoint(
        price_level=_lerp(left.price_level, right.price_level, ratio),
        signed_body_ratio=_lerp(left.signed_body_ratio, right.signed_body_ratio, ratio),
        upper_wick_ratio=_lerp(left.upper_wick_ratio, right.upper_wick_ratio, ratio),
        lower_wick_ratio=_lerp(left.lower_wick_ratio, right.lower_wick_ratio, ratio),
        vertical_span=_lerp(left.vertical_span, right.vertical_span, ratio),
    )


def _lerp(left: float, right: float, ratio: float) -> float:
    return left + (right - left) * ratio


def _failed_shape_extraction(message: str) -> ImageShapeExtractionResult:
    return ImageShapeExtractionResult(
        points=[],
        quality=ImageExtractionQuality(),
        warnings=[
            WarningMessage(
                code=WarningCode.IMAGE_CANDLE_EXTRACTION_FAILED,
                message=message,
            )
        ],
    )


def _extract_colored_candle_points(cv2, np, image, target_window_size: int) -> _ShapePointExtraction:
    region_detection = detect_chart_region(cv2, np, image, target_window_size)
    y_start, y_end, x_start, x_end = region_detection.region.as_tuple()
    crop = image[y_start:y_end, x_start:x_end]
    if crop.size == 0:
        return _ShapePointExtraction(points=[], region_confidence=region_detection.confidence)
    height, width = crop.shape[:2]
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)

    green_mask = cv2.inRange(hsv, np.array([55, 35, 35]), np.array([95, 255, 255]))
    red_mask_low = cv2.inRange(hsv, np.array([0, 35, 35]), np.array([12, 255, 255]))
    red_mask_high = cv2.inRange(hsv, np.array([160, 35, 35]), np.array([179, 255, 255]))
    red_mask = cv2.bitwise_or(red_mask_low, red_mask_high)
    candle_mask = cv2.bitwise_or(green_mask, red_mask)

    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (2, 2))
    candle_mask = cv2.morphologyEx(candle_mask, cv2.MORPH_CLOSE, kernel)
    contours, _ = cv2.findContours(candle_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    body_candidates: list[tuple[int, int, int, int, bool]] = []
    min_body_width = max(2, width // 500)
    min_body_height = max(3, height // 150)
    max_body_width = max(6, width // max(8, target_window_size // 2))

    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if w < min_body_width or h < min_body_height or w > max_body_width:
            continue
        if y < height * 0.03 or y + h > height * 0.97:
            continue
        green_area = int(cv2.countNonZero(green_mask[y:y + h, x:x + w]))
        red_area = int(cv2.countNonZero(red_mask[y:y + h, x:x + w]))
        if green_area + red_area < max(3, w * h * 0.2):
            continue
        body_candidates.append((x, y, w, h, green_area >= red_area))

    if not body_candidates:
        return _ShapePointExtraction(points=[], region_confidence=region_detection.confidence)

    merged_bodies = _merge_nearby_bodies(body_candidates)
    points: list[CandleFeaturePoint] = []
    for x, y, w, h, is_bullish in merged_bodies:
        x_start = max(0, x - max(1, w // 2))
        x_end = min(width, x + w + max(1, w // 2))
        column_mask = candle_mask[:, x_start:x_end]
        ys = np.where(column_mask > 0)[0]
        if len(ys) == 0:
            wick_top = y
            wick_bottom = y + h
        else:
            wick_top = int(max(0, ys.min()))
            wick_bottom = int(min(height - 1, ys.max()))

        body_top = y
        body_bottom = y + h
        total_range = max(1, wick_bottom - wick_top)
        close_y = body_top if is_bullish else body_bottom
        price_level = 1.0 - (close_y / max(1, height - 1))
        signed_body_ratio = h / total_range
        if not is_bullish:
            signed_body_ratio *= -1

        points.append(
            CandleFeaturePoint(
                price_level=float(price_level),
                signed_body_ratio=_clamp(signed_body_ratio, -1.0, 1.0),
                upper_wick_ratio=_clamp((body_top - wick_top) / total_range, 0.0, 1.0),
                lower_wick_ratio=_clamp((wick_bottom - body_bottom) / total_range, 0.0, 1.0),
            )
        )

    return _ShapePointExtraction(
        points=points,
        direct_detection_count=len(merged_bodies),
        evidence_count=len(merged_bodies),
        wick_detection_count=sum(
            1
            for point in points
            if point.upper_wick_ratio > 0.02 or point.lower_wick_ratio > 0.02
        ),
        region_confidence=region_detection.confidence,
    )


def _extract_monochrome_candle_points(cv2, np, image, target_window_size: int) -> _ShapePointExtraction:
    region_detection = detect_chart_region(cv2, np, image, target_window_size)
    y_start, y_end, x_start, x_end = region_detection.region.as_tuple()
    crop = image[y_start:y_end, x_start:x_end]
    if crop.size == 0:
        return _ShapePointExtraction(points=[], region_confidence=region_detection.confidence)

    crop_height, crop_width = crop.shape[:2]
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    blurred = cv2.GaussianBlur(gray, (3, 3), 0)
    edges = cv2.Canny(blurred, 40, 120)
    dark_mask = cv2.inRange(gray, 0, 90)
    light_mask = cv2.inRange(gray, 165, 255)
    foreground_mask = _sparse_monochrome_foreground(cv2, dark_mask, light_mask)
    candle_mask = cv2.bitwise_or(edges, foreground_mask)
    candle_mask = _remove_floating_ui_components(cv2, np, candle_mask, dark_mask)
    candle_mask = _clean_monochrome_component_mask(cv2, np, candle_mask, target_window_size)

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
        ys, xs = np.where(mask_slice > 0)
        if len(ys) < 3:
            raw_points.append(None)
            continue

        wick_top = int(np.min(ys))
        wick_bottom = int(np.max(ys))
        column_density = np.sum(mask_slice > 0, axis=1)
        dense_threshold = max(1, int(np.percentile(column_density[column_density > 0], 65)))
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
                signed_body_ratio=_clamp(inferred_sign * ((body_bottom - body_top) / total_range), -1.0, 1.0),
                upper_wick_ratio=_clamp((body_top - wick_top) / total_range, 0.0, 1.0),
                lower_wick_ratio=_clamp((wick_bottom - body_bottom) / total_range, 0.0, 1.0),
            )
        )
        valid_count += 1

    if valid_count < max(3, target_window_size // 8):
        return _ShapePointExtraction(
            points=[],
            direct_detection_count=valid_count,
            evidence_count=valid_count,
            region_confidence=region_detection.confidence,
        )
    filled_points = _fill_missing_feature_points(raw_points)
    return _ShapePointExtraction(
        points=filled_points,
        direct_detection_count=valid_count,
        evidence_count=valid_count,
        wick_detection_count=sum(
            1
            for point in raw_points
            if point is not None and (point.upper_wick_ratio > 0.02 or point.lower_wick_ratio > 0.02)
        ),
        region_confidence=region_detection.confidence,
    )


def _sparse_monochrome_foreground(cv2, dark_mask, light_mask):
    total_pixels = dark_mask.shape[0] * dark_mask.shape[1]
    dark_count = cv2.countNonZero(dark_mask)
    light_count = cv2.countNonZero(light_mask)
    candidates = []
    for mask, count in ((dark_mask, dark_count), (light_mask, light_count)):
        density = count / max(1, total_pixels)
        if 0.001 <= density <= 0.25:
            candidates.append((density, mask))
    if candidates:
        return min(candidates, key=lambda item: item[0])[1]
    if dark_count and dark_count <= light_count:
        return dark_mask
    if light_count and light_count < total_pixels * 0.5:
        return light_mask
    return dark_mask


def _merge_nearby_bodies(
    bodies: list[tuple[int, int, int, int, bool]]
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
