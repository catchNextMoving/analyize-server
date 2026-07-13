import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from statistics import mean
from zoneinfo import ZoneInfo

from app.domain.enums import CandleInterval, WarningCode
from app.features.chart_metadata import ChartMetadataExtractor, ExtractedChartMetadata
from app.schemas.analysis import AnalysisSearchRequest, DateRange, WarningMessage


_SYMBOL_SEARCH_MAX_Y_RATIO = 0.30
_INTERVAL_SEARCH_MAX_Y_RATIO = 0.36
_INTERVAL_TOKEN_PATTERN = re.compile(r"(?<![A-Za-z0-9])(1h|4h|1d|3d|1w|1day)(?![A-Za-z0-9])", re.IGNORECASE)
_INTERVAL_SCORE_CROP_LEFT_PADDING = 2
_INTERVAL_SCORE_CROP_RIGHT_PADDING = 3
_INTERVAL_SCORE_CROP_VERTICAL_PADDING = 2
_INTERVAL_CONFIDENCE_SCORE_WEIGHT = 0.35
_INTERVAL_BRIGHTNESS_SCORE_WEIGHT = 0.65
_TIME_AXIS_MIN_Y_RATIO = 0.55
_TIME_AXIS_MAX_Y_RATIO = 0.99
_CHART_LEFT_X_RATIO = 0.02
_CHART_RIGHT_X_RATIO = 0.86
_LEFT_EDGE_TICK_RATIO = 0.12
_SYMBOL_CONFIDENCE_WEIGHT = 0.35
_INTERVAL_CONFIDENCE_WEIGHT = 0.25
_TICK_CONFIDENCE_WEIGHT = 0.25
_RANGE_CONFIDENCE_WEIGHT = 0.15
_DEBUG_TOP_BAR_BOTTOM_RATIO = 0.18
_DEBUG_TIMEFRAME_BAR_TOP_RATIO = 0.25
_DEBUG_TIMEFRAME_BAR_BOTTOM_RATIO = 0.31
_DEBUG_X_AXIS_TOP_RATIO = 0.69
_DEBUG_X_AXIS_BOTTOM_RATIO = 0.76


@dataclass(frozen=True)
class OcrTextCandidate:
    text: str
    confidence: float
    box: tuple[tuple[float, float], ...]

    @property
    def center_x(self) -> float:
        return mean(point[0] for point in self.box)

    @property
    def center_y(self) -> float:
        return mean(point[1] for point in self.box)


@dataclass(frozen=True)
class ParsedTimeTick:
    raw_text: str
    timestamp: datetime
    confidence: float
    center_x: float


@dataclass(frozen=True)
class LocalMetadataExtraction:
    symbol: str | None
    interval: CandleInterval | None
    date_range: DateRange | None
    confidence: float
    symbol_candidates: tuple[OcrTextCandidate, ...]
    interval_candidates: tuple[OcrTextCandidate, ...]
    visible_time_ticks: tuple[ParsedTimeTick, ...]
    debug_images: tuple[str, ...] = ()
    warnings: tuple[WarningMessage, ...] = ()


class LocalChartMetadataExtractor(ChartMetadataExtractor):
    """Extracts chart metadata with local OpenCV/OCR and rule parsing.

    Structured request fields and lightweight filename/prompt hints still win.
    OCR fills missing fields and leaves OpenAI as a higher-cost fallback option.
    """

    def __init__(
        self,
        fallback_extractor: ChartMetadataExtractor | None = None,
        default_timezone: str = "Asia/Seoul",
        min_confidence: float = 0.55,
    ) -> None:
        self.fallback_extractor = fallback_extractor or ChartMetadataExtractor()
        self.default_timezone = default_timezone
        self.min_confidence = min_confidence

    def extract(
        self,
        request: AnalysisSearchRequest,
        image_bytes: bytes | None = None,
        image_filename: str | None = None,
    ) -> ExtractedChartMetadata:
        fallback = self.fallback_extractor.extract(
            request=request,
            image_bytes=image_bytes,
            image_filename=image_filename,
        )
        if not image_bytes:
            return fallback

        local = extract_local_chart_metadata(
            image_bytes=image_bytes,
            default_timezone=self.default_timezone,
        )
        warnings = [*fallback.warnings, *local.warnings]
        if local.confidence < self.min_confidence:
            warnings.append(
                WarningMessage(
                    code=WarningCode.LOW_METADATA_CONFIDENCE,
                    message=f"local OCR metadata confidence is low: {local.confidence:.2f}",
                )
            )

        symbol = fallback.symbol or local.symbol
        interval = fallback.interval or local.interval
        date_range = fallback.date_range or local.date_range
        uncertain_fields = tuple(
            field
            for field, value in (
                ("symbol", symbol),
                ("interval", interval),
                ("date_range", date_range),
            )
            if value is None
        )
        return ExtractedChartMetadata(
            symbol=symbol,
            interval=interval,
            date_range=date_range,
            warnings=warnings,
            exchange=fallback.exchange,
            chart_type=fallback.chart_type,
            confidence=local.confidence,
            uncertain_fields=uncertain_fields,
            visible_time_ticks=tuple(tick.raw_text for tick in local.visible_time_ticks),
            date_range_is_inferred=local.date_range is not None and fallback.date_range is None,
            date_range_inference_reason=(
                "local OCR x-axis tick interpolation"
                if local.date_range is not None and fallback.date_range is None
                else fallback.date_range_inference_reason
            ),
        )


def extract_local_chart_metadata(
    image_bytes: bytes,
    default_timezone: str = "Asia/Seoul",
    debug_dir: str | Path | None = None,
) -> LocalMetadataExtraction:
    try:
        import cv2
        import numpy as np
        from rapidocr_onnxruntime import RapidOCR
    except Exception as exc:
        return LocalMetadataExtraction(
            symbol=None,
            interval=None,
            date_range=None,
            confidence=0.0,
            symbol_candidates=(),
            interval_candidates=(),
            visible_time_ticks=(),
            warnings=(
                WarningMessage(
                    code=WarningCode.METADATA_EXTRACTION_FAILED,
                    message=f"local OCR dependencies are unavailable: {exc}",
                ),
            ),
        )

    image_array = np.frombuffer(image_bytes, dtype=np.uint8)
    image = cv2.imdecode(image_array, cv2.IMREAD_COLOR)
    if image is None:
        return LocalMetadataExtraction(
            symbol=None,
            interval=None,
            date_range=None,
            confidence=0.0,
            symbol_candidates=(),
            interval_candidates=(),
            visible_time_ticks=(),
            warnings=(
                WarningMessage(
                    code=WarningCode.METADATA_EXTRACTION_FAILED,
                    message="OpenCV could not decode image for local OCR metadata extraction",
                ),
            ),
        )

    debug_images = _write_debug_images(cv2, image, debug_dir)
    ocr_candidates = _run_ocr(RapidOCR(), image)
    symbol_candidates = _symbol_candidates(ocr_candidates, image.shape[0])
    interval_candidates = _interval_candidates(ocr_candidates, image.shape[0], image)
    symbol = symbol_candidates[0].text.upper() if symbol_candidates else None
    interval = _parse_interval(interval_candidates[0].text) if interval_candidates else None
    time_ticks = _visible_time_ticks(ocr_candidates, image.shape[0], default_timezone)
    candle_x_range = _estimate_visible_candle_x_range(cv2, np, image)
    last_candle_x = candle_x_range[1] if candle_x_range is not None else None
    date_range = _infer_visible_date_range(
        time_ticks,
        image.shape[1],
        interval,
        last_candle_x=last_candle_x,
    )
    if interval is None and date_range is not None:
        candle_count_estimate = _estimate_visible_candle_count(cv2, np, image)
        interval = _infer_interval_from_date_range_and_candle_count(date_range, candle_count_estimate)
        if interval is not None:
            date_range = _infer_visible_date_range(
                time_ticks,
                image.shape[1],
                interval,
                last_candle_x=last_candle_x,
            )
    confidence = _metadata_confidence(symbol_candidates, interval_candidates, time_ticks, date_range)

    return LocalMetadataExtraction(
        symbol=symbol,
        interval=interval,
        date_range=date_range,
        confidence=confidence,
        symbol_candidates=tuple(symbol_candidates),
        interval_candidates=tuple(interval_candidates),
        visible_time_ticks=tuple(time_ticks),
        debug_images=tuple(debug_images),
    )


def _run_ocr(ocr, image) -> list[OcrTextCandidate]:
    result, _ = ocr(image)
    candidates: list[OcrTextCandidate] = []
    for item in result or []:
        if len(item) < 3:
            continue
        raw_box, text, confidence = item
        try:
            score = float(confidence)
        except (TypeError, ValueError):
            score = 0.0
        box = tuple((float(point[0]), float(point[1])) for point in raw_box)
        candidates.append(OcrTextCandidate(text=str(text).strip(), confidence=score, box=box))
    return candidates


def _symbol_candidates(candidates: list[OcrTextCandidate], image_height: int) -> list[OcrTextCandidate]:
    symbol_pattern = re.compile(r"(?<![A-Z0-9])([A-Z]{2,12}USDT)(?![A-Z0-9])")
    matches: list[OcrTextCandidate] = []
    for candidate in candidates:
        if candidate.center_y > image_height * _SYMBOL_SEARCH_MAX_Y_RATIO:
            continue
        normalized = candidate.text.upper().replace(" ", "")
        match = symbol_pattern.search(normalized)
        if match:
            matches.append(
                OcrTextCandidate(
                    text=match.group(1),
                    confidence=candidate.confidence,
                    box=candidate.box,
                )
            )
    return sorted(matches, key=lambda item: item.confidence, reverse=True)


def _interval_candidates(candidates: list[OcrTextCandidate], image_height: int, image=None) -> list[OcrTextCandidate]:
    matches: list[OcrTextCandidate] = []
    for candidate in candidates:
        if candidate.center_y > image_height * _INTERVAL_SEARCH_MAX_Y_RATIO:
            continue
        matches.extend(_interval_token_candidates(candidate))
    return sorted(matches, key=lambda item: _interval_candidate_score(item, image), reverse=True)


def _interval_token_candidates(candidate: OcrTextCandidate) -> list[OcrTextCandidate]:
    exact_interval = _parse_interval(candidate.text)
    if exact_interval is not None:
        return [
            OcrTextCandidate(
                text=exact_interval.value,
                confidence=candidate.confidence,
                box=candidate.box,
            )
        ]

    token_matches = list(_INTERVAL_TOKEN_PATTERN.finditer(candidate.text))
    if not token_matches:
        return []

    text_length = max(1, len(candidate.text))
    left = min(point[0] for point in candidate.box)
    right = max(point[0] for point in candidate.box)
    top = min(point[1] for point in candidate.box)
    bottom = max(point[1] for point in candidate.box)
    width = max(1.0, right - left)
    interval_candidates: list[OcrTextCandidate] = []
    for match in token_matches:
        interval = _parse_interval(match.group(1))
        if interval is None:
            continue
        token_left = left + width * (match.start(1) / text_length)
        token_right = left + width * (match.end(1) / text_length)
        interval_candidates.append(
            OcrTextCandidate(
                text=interval.value,
                confidence=candidate.confidence,
                box=((token_left, top), (token_right, top), (token_right, bottom), (token_left, bottom)),
            )
        )
    return interval_candidates


def _interval_candidate_score(candidate: OcrTextCandidate, image) -> float:
    if image is None:
        return candidate.confidence
    try:
        import cv2
        import numpy as np
    except Exception:
        return candidate.confidence
    height, width = image.shape[:2]
    left = max(0, int(min(point[0] for point in candidate.box)) - _INTERVAL_SCORE_CROP_LEFT_PADDING)
    right = min(width, int(max(point[0] for point in candidate.box)) + _INTERVAL_SCORE_CROP_RIGHT_PADDING)
    top = max(0, int(min(point[1] for point in candidate.box)) - _INTERVAL_SCORE_CROP_VERTICAL_PADDING)
    bottom = min(height, int(max(point[1] for point in candidate.box)) + _INTERVAL_SCORE_CROP_VERTICAL_PADDING + 1)
    crop = image[top:bottom, left:right]
    if crop.size == 0:
        return candidate.confidence
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    brightness = float(np.percentile(gray, 90)) / 255.0
    return (
        candidate.confidence * _INTERVAL_CONFIDENCE_SCORE_WEIGHT
        + brightness * _INTERVAL_BRIGHTNESS_SCORE_WEIGHT
    )


def _parse_interval(text: str) -> CandleInterval | None:
    normalized = text.strip().lower().replace(" ", "")
    aliases = {
        "1h": CandleInterval.ONE_HOUR,
        "4h": CandleInterval.FOUR_HOURS,
        "1d": CandleInterval.ONE_DAY,
        "1day": CandleInterval.ONE_DAY,
        "1w": CandleInterval.ONE_WEEK,
        "3d": CandleInterval.THREE_DAYS,
    }
    return aliases.get(normalized)


def _visible_time_ticks(
    candidates: list[OcrTextCandidate],
    image_height: int,
    default_timezone: str,
) -> list[ParsedTimeTick]:
    timezone = ZoneInfo(default_timezone)
    year_hint = _first_visible_year(candidates)
    ticks: list[ParsedTimeTick] = []
    for candidate in candidates:
        if not (image_height * _TIME_AXIS_MIN_Y_RATIO <= candidate.center_y <= image_height * _TIME_AXIS_MAX_Y_RATIO):
            continue
        timestamp = _parse_time_tick(candidate.text, timezone, year_hint)
        if timestamp is None:
            continue
        ticks.append(
            ParsedTimeTick(
                raw_text=candidate.text,
                timestamp=timestamp,
                confidence=candidate.confidence,
                center_x=candidate.center_x,
            )
        )
    return _dedupe_time_ticks(ticks)


def _first_visible_year(candidates: list[OcrTextCandidate]) -> int | None:
    for candidate in candidates:
        match = re.search(r"(?<!\d)(20\d{2})[-./]\d{1,2}[-./]\d{1,2}", candidate.text)
        if match:
            return int(match.group(1))
    return None


def _parse_time_tick(text: str, timezone: ZoneInfo, year_hint: int | None) -> datetime | None:
    normalized = re.sub(r"(\d{4}[-./]\d{1,2}[-./]\d{2})(\d{2}:\d{2})", r"\1 \2", text.strip())
    full = re.search(
        r"(?<!\d)(20\d{2})[-./](\d{1,2})[-./](\d{1,2})(?:\s*(\d{1,2}):(\d{2}))?",
        normalized,
    )
    if full:
        year, month, day, hour, minute = full.groups()
        return _safe_datetime(
            int(year),
            int(month),
            int(day),
            int(hour or 0),
            int(minute or 0),
            timezone,
        )

    year_only = re.fullmatch(r"\s*(20\d{2})\s*", normalized)
    if year_only:
        return _safe_datetime(int(year_only.group(1)), 1, 1, 0, 0, timezone)

    partial = re.search(r"(?<!\d)(\d{1,2})[-./](\d{1,2})\s+(\d{1,2}):(\d{2})(?!\d)", normalized)
    if partial and year_hint is not None:
        month, day, hour, minute = partial.groups()
        return _safe_datetime(
            year_hint,
            int(month),
            int(day),
            int(hour),
            int(minute),
            timezone,
        )
    return None


def _safe_datetime(
    year: int,
    month: int,
    day: int,
    hour: int,
    minute: int,
    timezone: ZoneInfo,
) -> datetime | None:
    try:
        return datetime(year, month, day, hour, minute, tzinfo=timezone)
    except ValueError:
        return None


def _dedupe_time_ticks(ticks: list[ParsedTimeTick]) -> list[ParsedTimeTick]:
    by_timestamp: dict[datetime, ParsedTimeTick] = {}
    for tick in ticks:
        previous = by_timestamp.get(tick.timestamp)
        if previous is None or tick.confidence > previous.confidence:
            by_timestamp[tick.timestamp] = tick
    return sorted(by_timestamp.values(), key=lambda item: item.timestamp)


def _infer_visible_date_range(
    ticks: list[ParsedTimeTick],
    image_width: int,
    interval: CandleInterval | None = None,
    last_candle_x: float | None = None,
) -> DateRange | None:
    if len(ticks) < 2:
        return None

    full_ticks = [tick for tick in ticks if re.search(r"20\d{2}", tick.raw_text)]
    fit_ticks = full_ticks if len(full_ticks) >= 2 else ticks
    if len(fit_ticks) < 2:
        start_time = min(tick.timestamp for tick in ticks)
        end_time = max(tick.timestamp for tick in ticks)
        return DateRange(start_time=start_time, end_time=end_time) if end_time > start_time else None

    first = fit_ticks[0]
    last = fit_ticks[-1]
    x_delta = last.center_x - first.center_x
    if abs(x_delta) < 1:
        start_time = min(tick.timestamp for tick in ticks)
        end_time = max(tick.timestamp for tick in ticks)
        return DateRange(start_time=start_time, end_time=end_time) if end_time > start_time else None

    seconds_per_pixel = (last.timestamp - first.timestamp).total_seconds() / x_delta
    chart_left_x = image_width * _CHART_LEFT_X_RATIO
    chart_right_x = image_width * _CHART_RIGHT_X_RATIO
    inferred_start = first.timestamp - timedelta(seconds=(first.center_x - chart_left_x) * seconds_per_pixel)
    rightmost_tick_x = max(tick.center_x for tick in fit_ticks)
    uses_detected_candle_end = (
        last_candle_x is not None
        and max(chart_left_x, rightmost_tick_x) <= last_candle_x <= chart_right_x
    )
    end_x = chart_right_x
    if uses_detected_candle_end:
        assert last_candle_x is not None
        end_x = last_candle_x
    inferred_end = last.timestamp + timedelta(seconds=(end_x - last.center_x) * seconds_per_pixel)
    min_tick = min(tick.timestamp for tick in ticks)
    max_tick = max(tick.timestamp for tick in ticks)
    start_time = _round_to_interval_anchor(inferred_start, interval, min_tick)
    if first.center_x <= image_width * _LEFT_EDGE_TICK_RATIO and start_time < min_tick:
        start_time = min_tick
    else:
        start_time = min(min_tick, start_time)
    end_time = _round_to_interval_anchor(inferred_end, interval, max_tick)
    if not uses_detected_candle_end:
        end_time = max(max_tick, end_time)
    elif interval is not None:
        end_time += _interval_duration(interval)
    if end_time <= start_time:
        return None
    return DateRange(start_time=start_time, end_time=end_time)


def _estimate_visible_candle_count(cv2, np, image) -> int | None:
    try:
        from app.features.chart_shape import _estimate_candle_count
    except Exception:
        return None
    return _estimate_candle_count(cv2, np, image)


def _estimate_visible_candle_x_range(cv2, np, image) -> tuple[float, float] | None:
    try:
        from app.features.chart_shape import _estimate_visible_candle_x_range as estimate_x_range
    except Exception:
        return None
    return estimate_x_range(cv2, np, image)


def _infer_interval_from_date_range_and_candle_count(
    date_range: DateRange,
    candle_count: int | None,
) -> CandleInterval | None:
    if candle_count is None or candle_count <= 0:
        return None
    total_seconds = (date_range.end_time - date_range.start_time).total_seconds()
    if total_seconds <= 0:
        return None
    seconds_per_candle = total_seconds / candle_count
    intervals = {
        CandleInterval.ONE_HOUR: timedelta(hours=1).total_seconds(),
        CandleInterval.FOUR_HOURS: timedelta(hours=4).total_seconds(),
        CandleInterval.ONE_DAY: timedelta(days=1).total_seconds(),
        CandleInterval.THREE_DAYS: timedelta(days=3).total_seconds(),
        CandleInterval.ONE_WEEK: timedelta(weeks=1).total_seconds(),
    }
    return min(intervals, key=lambda interval: abs(intervals[interval] - seconds_per_candle))


def _round_to_interval_anchor(
    value: datetime,
    interval: CandleInterval | None,
    anchor: datetime,
) -> datetime:
    if interval is not None:
        duration = _interval_duration(interval)
        step_count = round((value - anchor) / duration)
        return anchor + (duration * step_count)
    return _round_to_nearest_hour(value)


def _interval_duration(interval: CandleInterval) -> timedelta:
    return {
        CandleInterval.ONE_HOUR: timedelta(hours=1),
        CandleInterval.FOUR_HOURS: timedelta(hours=4),
        CandleInterval.ONE_DAY: timedelta(days=1),
        CandleInterval.THREE_DAYS: timedelta(days=3),
        CandleInterval.ONE_WEEK: timedelta(weeks=1),
    }[interval]


def _round_to_nearest_hour(value: datetime) -> datetime:
    discard = timedelta(minutes=value.minute, seconds=value.second, microseconds=value.microsecond)
    value -= discard
    if discard >= timedelta(minutes=30):
        value += timedelta(hours=1)
    return value


def _metadata_confidence(
    symbol_candidates: list[OcrTextCandidate],
    interval_candidates: list[OcrTextCandidate],
    time_ticks: list[ParsedTimeTick],
    date_range: DateRange | None,
) -> float:
    symbol_score = symbol_candidates[0].confidence if symbol_candidates else 0.0
    interval_score = interval_candidates[0].confidence if interval_candidates else 0.0
    tick_score = min(1.0, len(time_ticks) / 3)
    if time_ticks:
        tick_score *= mean(tick.confidence for tick in time_ticks)
    range_score = 1.0 if date_range is not None else 0.0
    return round(
        (symbol_score * _SYMBOL_CONFIDENCE_WEIGHT)
        + (interval_score * _INTERVAL_CONFIDENCE_WEIGHT)
        + (tick_score * _TICK_CONFIDENCE_WEIGHT)
        + (range_score * _RANGE_CONFIDENCE_WEIGHT),
        4,
    )


def _write_debug_images(cv2, image, debug_dir: str | Path | None) -> list[str]:
    if debug_dir is None:
        return []
    directory = Path(debug_dir)
    directory.mkdir(parents=True, exist_ok=True)
    height, width = image.shape[:2]
    crops = {
        "top_bar.jpg": image[0 : int(height * _DEBUG_TOP_BAR_BOTTOM_RATIO), 0:width],
        "timeframe_bar.jpg": image[
            int(height * _DEBUG_TIMEFRAME_BAR_TOP_RATIO) : int(height * _DEBUG_TIMEFRAME_BAR_BOTTOM_RATIO),
            0:width,
        ],
        "x_axis.jpg": image[int(height * _DEBUG_X_AXIS_TOP_RATIO) : int(height * _DEBUG_X_AXIS_BOTTOM_RATIO), 0:width],
    }
    paths: list[str] = []
    for name, crop in crops.items():
        path = directory / name
        cv2.imwrite(str(path), crop)
        paths.append(str(path))
    return paths
