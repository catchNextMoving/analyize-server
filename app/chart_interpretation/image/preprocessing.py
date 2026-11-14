from app.chart_interpretation.image.candle_detection import (
    ColorCandleDetection,
    has_sufficient_candle_mask,
    prepare_color_candle_detection,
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
    if detection is None or not has_sufficient_candle_mask(cv2, detection): return None  # fmt: skip # noqa: E701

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

    min_run_width = max(
        1,
        int(round(detection.crop_width / (_PROBE_WINDOW_SIZE * 6))),
    )
    candle_runs = [
        (left, right) for left, right in runs if right - left + 1 >= min_run_width
    ]
    if len(candle_runs) < 3: return None  # fmt: skip # noqa: E701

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
    if run_width <= typical_run_width * 2: return (left + right) / 2  # fmt: skip # noqa: E701
    return float(right if use_right_edge else left)
