import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from statistics import mean
from time import perf_counter
from uuid import uuid4
from zoneinfo import ZoneInfo

from app.core.deadline import current_request_id
from app.domain.enums import CandleInterval, ProductForm, WarningCode
from app.domain.intervals import interval_duration
from app.features.chart_metadata import ChartMetadataExtractor, ExtractedChartMetadata
from app.features.image_candle_count import (
    ImageCandlePreprocessing,
    estimate_candle_count,
    estimate_visible_candle_x_range,
)
from app.features.ocr_runtime import OcrRuntimeError, get_rapid_ocr_engine
from app.schemas.analysis import AnalysisSearchRequest, DateRange, WarningMessage


_SYMBOL_SEARCH_MAX_Y_RATIO = 0.30
_INTERVAL_SEARCH_MAX_Y_RATIO = 0.36
_INTERVAL_TOKEN_PATTERN = re.compile(
    r"(?<![A-Za-z0-9가-힣])"
    r"(5m|15m|30m|1h|4h|1d|3d|1w|1day|5분봉?|15분봉?|30분봉?|일봉?|주봉?)"
    r"(?![A-Za-z0-9가-힣])",
    re.IGNORECASE,
)
_INTERVAL_SCORE_CROP_LEFT_PADDING = 2
_INTERVAL_SCORE_CROP_RIGHT_PADDING = 3
_INTERVAL_SCORE_CROP_VERTICAL_PADDING = 2
_INTERVAL_CONFIDENCE_SCORE_WEIGHT = 0.35
_INTERVAL_BRIGHTNESS_SCORE_WEIGHT = 0.65
_PREFERRED_TIMEFRAME_BAR_TOP_RATIO = 0.24
_PREFERRED_TIMEFRAME_BAR_BOTTOM_RATIO = 0.32
_TIME_AXIS_MIN_Y_RATIO = 0.55
_TIME_AXIS_MAX_Y_RATIO = 0.99
_TIME_AXIS_ROW_TOLERANCE_RATIO = 0.025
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
_CANDLE_COUNT_BADGE_MIN_X_RATIO = 0.78
_CANDLE_COUNT_BADGE_MIN_Y_RATIO = 0.25
_CANDLE_COUNT_BADGE_MAX_Y_RATIO = 0.45
_CANDLE_COUNT_BADGE_MIN_VALUE = 12
_CANDLE_COUNT_BADGE_MAX_VALUE = 3000
_CANDLE_COUNT_BADGE_MIN_CONFIDENCE = 0.45

logger = logging.getLogger(__name__)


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
    interval_source: str | None = None
    interval_confidence: float | None = None
    candle_count_hint: int | None = None
    asset_class: str | None = None
    instrument_type: str | None = None
    product_form: ProductForm | None = None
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

        symbol_is_usable = _local_symbol_confidence(local) >= self.min_confidence
        interval_is_usable = _local_interval_confidence(local) >= self.min_confidence
        date_range_is_usable = (
            _local_date_range_confidence(local) >= self.min_confidence
        )
        local_metadata_is_usable = any(
            (symbol_is_usable, interval_is_usable, date_range_is_usable)
        )

        symbol = fallback.symbol or (local.symbol if symbol_is_usable else None)
        interval = fallback.interval or (local.interval if interval_is_usable else None)
        date_range = fallback.date_range or (
            local.date_range if date_range_is_usable else None
        )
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
            instrument_name=fallback.instrument_name,
            asset_class=fallback.asset_class
            or (local.asset_class if symbol_is_usable else None),
            instrument_type=fallback.instrument_type
            or (local.instrument_type if symbol_is_usable else None),
            product_form=fallback.product_form
            or (local.product_form if symbol_is_usable else None),
            exchange=fallback.exchange,
            chart_type=fallback.chart_type,
            confidence=local.confidence,
            uncertain_fields=uncertain_fields,
            visible_time_ticks=tuple(
                tick.raw_text for tick in local.visible_time_ticks
            ),
            candle_count_hint=(
                local.candle_count_hint if local_metadata_is_usable else None
            ),
            date_range_is_inferred=(
                date_range_is_usable
                and local.date_range is not None
                and fallback.date_range is None
            ),
            date_range_inference_reason=(
                "local OCR x-axis tick interpolation"
                if (
                    date_range_is_usable
                    and local.date_range is not None
                    and fallback.date_range is None
                )
                else fallback.date_range_inference_reason
            ),
        )


def _local_symbol_confidence(local: LocalMetadataExtraction) -> float:
    if local.symbol is None:
        return 0.0
    normalized_symbol = local.symbol.upper().replace(" ", "")
    return max(
        (
            candidate.confidence
            for candidate in local.symbol_candidates
            if candidate.text.upper().replace(" ", "") == normalized_symbol
        ),
        default=0.0,
    )


def _local_interval_confidence(local: LocalMetadataExtraction) -> float:
    if local.interval is None:
        return 0.0
    if local.interval_confidence is not None:
        return local.interval_confidence
    return max(
        (
            candidate.confidence
            for candidate in local.interval_candidates
            if _parse_interval(candidate.text) == local.interval
        ),
        default=0.0,
    )


def _local_date_range_confidence(local: LocalMetadataExtraction) -> float:
    if local.date_range is None or len(local.visible_time_ticks) < 2:
        return 0.0
    return mean(tick.confidence for tick in local.visible_time_ticks)


def extract_local_chart_metadata(
    image_bytes: bytes,
    default_timezone: str = "Asia/Seoul",
    debug_dir: str | Path | None = None,
) -> LocalMetadataExtraction:
    started_at = perf_counter()
    try:
        return _extract_local_chart_metadata(
            image_bytes=image_bytes,
            default_timezone=default_timezone,
            debug_dir=debug_dir,
        )
    except Exception as exc:
        logger.warning(
            "Local OCR metadata processing failed",
            extra={
                "request_id": current_request_id(),
                "failure_stage": "local_ocr_metadata_processing",
                "error_type": type(exc).__name__,
                "elapsed_ms": round((perf_counter() - started_at) * 1000),
            },
        )
        return _failed_local_metadata("local OCR metadata extraction failed")


def _extract_local_chart_metadata(
    image_bytes: bytes,
    default_timezone: str = "Asia/Seoul",
    debug_dir: str | Path | None = None,
) -> LocalMetadataExtraction:
    try:
        import cv2
        import numpy as np
    except ImportError:
        return _failed_local_metadata("local OCR dependencies are unavailable")

    image_array = np.frombuffer(image_bytes, dtype=np.uint8)
    image = cv2.imdecode(image_array, cv2.IMREAD_COLOR)
    if image is None:
        return _failed_local_metadata(
            "OpenCV could not decode image for local OCR metadata extraction"
        )

    debug_images = _write_debug_images(cv2, image, debug_dir)
    started_at = perf_counter()
    try:
        raw_ocr_result = get_rapid_ocr_engine().run(image)
    except OcrRuntimeError as exc:
        logger.warning(
            "Local OCR metadata extraction failed",
            extra={
                "request_id": current_request_id(),
                "failure_stage": "local_ocr_metadata",
                "error_type": type(exc).__name__,
                "elapsed_ms": round((perf_counter() - started_at) * 1000),
            },
        )
        return _failed_local_metadata("local OCR metadata extraction failed")
    ocr_candidates = _parse_ocr_result(raw_ocr_result)
    candle_count_hint = _candle_count_badge_hint(ocr_candidates, image)
    asset_class, instrument_type, product_form = _classify_instrument(ocr_candidates)
    symbol_candidates = _symbol_candidates(ocr_candidates, image.shape[0])
    interval_candidates = _interval_candidates(ocr_candidates, image.shape[0], image)
    selected_mobile_interval = None
    if not interval_candidates:
        selected_mobile_interval = _selected_mobile_timeframe_candidate(cv2, np, image)
        if selected_mobile_interval is not None:
            interval_candidates = [selected_mobile_interval]
    symbol = symbol_candidates[0].text.upper() if symbol_candidates else None
    interval = (
        _parse_interval(interval_candidates[0].text) if interval_candidates else None
    )
    interval_source = (
        "visual_selection"
        if selected_mobile_interval is not None
        else ("ocr" if interval is not None else None)
    )
    interval_confidence = (
        interval_candidates[0].confidence if interval_candidates else None
    )
    time_ticks = _visible_time_ticks(ocr_candidates, image.shape[0], default_timezone)
    preprocessing = ImageCandlePreprocessing(cv2, np, image)
    candle_x_range = estimate_visible_candle_x_range(
        cv2,
        np,
        image,
        preprocessing=preprocessing,
    )
    last_candle_x = candle_x_range[1] if candle_x_range is not None else None
    date_range = _infer_visible_date_range(
        time_ticks,
        image.shape[1],
        interval,
        last_candle_x=last_candle_x,
    )
    if interval is None and date_range is not None and symbol is not None:
        candle_count_estimate = estimate_candle_count(
            cv2,
            np,
            image,
            preprocessing=preprocessing,
        )
        interval = _infer_interval_from_date_range_and_candle_count(
            date_range, candle_count_estimate
        )
        if interval is not None:
            interval_source = "inferred"
            interval_confidence = _inferred_interval_confidence(
                date_range,
                candle_count_estimate,
                interval,
                time_ticks,
            )
            date_range = _infer_visible_date_range(
                time_ticks,
                image.shape[1],
                interval,
                last_candle_x=last_candle_x,
            )
    confidence = _metadata_confidence(
        symbol_candidates, interval_candidates, time_ticks, date_range
    )

    return LocalMetadataExtraction(
        symbol=symbol,
        interval=interval,
        date_range=date_range,
        confidence=confidence,
        symbol_candidates=tuple(symbol_candidates),
        interval_candidates=tuple(interval_candidates),
        visible_time_ticks=tuple(time_ticks),
        interval_source=interval_source,
        interval_confidence=interval_confidence,
        candle_count_hint=candle_count_hint,
        asset_class=asset_class,
        instrument_type=instrument_type,
        product_form=product_form,
        debug_images=tuple(debug_images),
    )


def _failed_local_metadata(message: str) -> LocalMetadataExtraction:
    return LocalMetadataExtraction(
        symbol=None,
        interval=None,
        date_range=None,
        confidence=0.0,
        symbol_candidates=(),
        interval_candidates=(),
        visible_time_ticks=(),
        candle_count_hint=None,
        warnings=(
            WarningMessage(
                code=WarningCode.METADATA_EXTRACTION_FAILED,
                message=message,
            ),
        ),
    )


def _classify_instrument(
    candidates: list[OcrTextCandidate],
) -> tuple[str | None, str | None, ProductForm | None]:
    text = " ".join(candidate.text for candidate in candidates).upper().replace(" ", "")
    equity_markers = ("국내주식", "주식현재가", "코스피", "KOSPI", "코스닥", "KOSDAQ")
    derivative_markers = ("주식선물", "선물", "FUTURES", "옵션", "OPTION")
    if not any(marker in text for marker in equity_markers):
        return None, None, None
    if any(marker in text for marker in derivative_markers):
        instrument_type = (
            "stock_future"
            if "옵션" not in text and "OPTION" not in text
            else "stock_option"
        )
        return "equity", instrument_type, ProductForm.DERIVATIVE
    return "equity", "common_stock", ProductForm.CASH


def _parse_ocr_result(result) -> list[OcrTextCandidate]:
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
        candidates.append(
            OcrTextCandidate(text=str(text).strip(), confidence=score, box=box)
        )
    return candidates


def _candle_count_badge_hint(
    candidates: list[OcrTextCandidate],
    image,
) -> int | None:
    height, width = image.shape[:2]
    matches: list[tuple[float, int]] = []
    for candidate in candidates:
        normalized = candidate.text.strip().replace(" ", "")
        if not re.fullmatch(r"[1-9]\d{1,3}", normalized):
            continue
        value = int(normalized)
        if not _CANDLE_COUNT_BADGE_MIN_VALUE <= value <= _CANDLE_COUNT_BADGE_MAX_VALUE:
            continue
        if candidate.confidence < _CANDLE_COUNT_BADGE_MIN_CONFIDENCE:
            continue
        box_width = max(point[0] for point in candidate.box) - min(
            point[0] for point in candidate.box
        )
        box_height = max(point[1] for point in candidate.box) - min(
            point[1] for point in candidate.box
        )
        if box_width < box_height * 1.3:
            continue
        if candidate.center_x < width * _CANDLE_COUNT_BADGE_MIN_X_RATIO:
            continue
        if not (
            height * _CANDLE_COUNT_BADGE_MIN_Y_RATIO
            <= candidate.center_y
            <= height * _CANDLE_COUNT_BADGE_MAX_Y_RATIO
        ):
            continue
        matches.append((candidate.confidence, value))
    if not matches:
        return None
    return max(matches, key=lambda item: item[0])[1]


def _symbol_candidates(
    candidates: list[OcrTextCandidate], image_height: int
) -> list[OcrTextCandidate]:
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


def _interval_candidates(
    candidates: list[OcrTextCandidate], image_height: int, image=None
) -> list[OcrTextCandidate]:
    matches: list[OcrTextCandidate] = []
    for candidate in candidates:
        if candidate.center_y > image_height * _INTERVAL_SEARCH_MAX_Y_RATIO:
            continue
        matches.extend(_interval_token_candidates(candidate))
    timeframe_bar_matches = [
        candidate
        for candidate in matches
        if image_height * _PREFERRED_TIMEFRAME_BAR_TOP_RATIO
        <= candidate.center_y
        <= image_height * _PREFERRED_TIMEFRAME_BAR_BOTTOM_RATIO
    ]
    if timeframe_bar_matches:
        matches = timeframe_bar_matches
    return sorted(
        matches, key=lambda item: _interval_candidate_score(item, image), reverse=True
    )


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
                box=(
                    (token_left, top),
                    (token_right, top),
                    (token_right, bottom),
                    (token_left, bottom),
                ),
            )
        )
    return interval_candidates


def _interval_candidate_score(candidate: OcrTextCandidate, image) -> float:
    if image is None:
        return candidate.confidence
    try:
        import cv2
        import numpy as np
    except ImportError:
        return candidate.confidence
    height, width = image.shape[:2]
    left = max(
        0,
        int(min(point[0] for point in candidate.box))
        - _INTERVAL_SCORE_CROP_LEFT_PADDING,
    )
    right = min(
        width,
        int(max(point[0] for point in candidate.box))
        + _INTERVAL_SCORE_CROP_RIGHT_PADDING,
    )
    top = max(
        0,
        int(min(point[1] for point in candidate.box))
        - _INTERVAL_SCORE_CROP_VERTICAL_PADDING,
    )
    bottom = min(
        height,
        int(max(point[1] for point in candidate.box))
        + _INTERVAL_SCORE_CROP_VERTICAL_PADDING
        + 1,
    )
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
        "5m": CandleInterval.FIVE_MINUTES,
        "15m": CandleInterval.FIFTEEN_MINUTES,
        "30m": CandleInterval.THIRTY_MINUTES,
        "5분": CandleInterval.FIVE_MINUTES,
        "5분봉": CandleInterval.FIVE_MINUTES,
        "15분": CandleInterval.FIFTEEN_MINUTES,
        "15분봉": CandleInterval.FIFTEEN_MINUTES,
        "30분": CandleInterval.THIRTY_MINUTES,
        "30분봉": CandleInterval.THIRTY_MINUTES,
        "1h": CandleInterval.ONE_HOUR,
        "4h": CandleInterval.FOUR_HOURS,
        "1d": CandleInterval.ONE_DAY,
        "1day": CandleInterval.ONE_DAY,
        "1w": CandleInterval.ONE_WEEK,
        "3d": CandleInterval.THREE_DAYS,
        "일": CandleInterval.ONE_DAY,
        "일봉": CandleInterval.ONE_DAY,
        "주": CandleInterval.ONE_WEEK,
        "주봉": CandleInterval.ONE_WEEK,
    }
    return aliases.get(normalized)


def _selected_mobile_timeframe_candidate(cv2, np, image) -> OcrTextCandidate | None:
    """Recognizes the green selected daily/weekly tab used by Korean mobile stock charts."""
    height, width = image.shape[:2]
    if height / max(1, width) < 1.4:
        return None
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    green_mask = cv2.inRange(hsv, (30, 60, 70), (90, 255, 255))
    green_mask[: int(height * 0.20), :] = 0
    green_mask[int(height * 0.40) :, :] = 0
    component_count, _labels, stats, centroids = cv2.connectedComponentsWithStats(
        green_mask, connectivity=8
    )
    candidates: list[tuple[int, int, int, int, int, float, float]] = []
    for label in range(1, component_count):
        x, y, component_width, component_height, area = (
            int(value) for value in stats[label]
        )
        center_x, center_y = (float(value) for value in centroids[label])
        if not (width * 0.05 <= component_width <= width * 0.18):
            continue
        if not (height * 0.02 <= component_height <= height * 0.08):
            continue
        if area < component_width * component_height * 0.55:
            continue
        candidates.append(
            (x, y, component_width, component_height, area, center_x, center_y)
        )
    if not candidates:
        return None

    x, y, component_width, component_height, _area, center_x, _center_y = max(
        candidates,
        key=lambda item: item[4],
    )
    center_ratio = center_x / width
    if 0.18 <= center_ratio < 0.30:
        interval = CandleInterval.ONE_DAY
    elif 0.30 <= center_ratio < 0.40:
        interval = CandleInterval.ONE_WEEK
    else:
        return None
    return OcrTextCandidate(
        text=interval.value,
        confidence=0.80,
        box=(
            (float(x), float(y)),
            (float(x + component_width), float(y)),
            (float(x + component_width), float(y + component_height)),
            (float(x), float(y + component_height)),
        ),
    )


def _visible_time_ticks(
    candidates: list[OcrTextCandidate],
    image_height: int,
    default_timezone: str,
) -> list[ParsedTimeTick]:
    timezone = ZoneInfo(default_timezone)
    date_candidates = [
        candidate
        for candidate in candidates
        if image_height * _TIME_AXIS_MIN_Y_RATIO
        <= candidate.center_y
        <= image_height * _TIME_AXIS_MAX_Y_RATIO
        and _looks_like_time_tick(candidate.text)
        and _is_calendar_valid_time_tick(candidate.text, timezone)
    ]
    axis_candidates = _select_time_axis_row(date_candidates, image_height, timezone)
    ticks = _resolve_time_axis_candidates(axis_candidates, timezone)
    return _dedupe_time_ticks(ticks)


def _looks_like_time_tick(text: str) -> bool:
    normalized = re.sub(
        r"(\d{4}[-./]\d{1,2}[-./]\d{2})(\d{2}:\d{2})", r"\1 \2", text.strip()
    )
    if not re.fullmatch(r"[\d\s./:-]+", normalized):
        return False
    if re.fullmatch(r"\d+(?:[.,]\d+)?\s*[KMBT]", normalized, flags=re.IGNORECASE):
        return False
    return bool(
        re.search(r"(?<!\d)(?:20\d{2}|\d{2})[-./]\d{1,2}[-./]\d{1,2}(?!\d)", normalized)
        or re.search(
            r"(?<!\d)\d{1,2}[-./]\d{1,2}(?:\s+\d{1,2}:\d{2})?(?!\d)", normalized
        )
        or re.fullmatch(r"\s*20\d{2}\s*", normalized)
    )


def _select_time_axis_row(
    candidates: list[OcrTextCandidate],
    image_height: int,
    timezone: ZoneInfo,
) -> list[OcrTextCandidate]:
    if len(candidates) <= 1:
        return candidates
    tolerance = max(4.0, image_height * _TIME_AXIS_ROW_TOLERANCE_RATIO)
    rows: list[list[OcrTextCandidate]] = []
    for candidate in sorted(candidates, key=lambda item: item.center_y):
        for row in rows:
            if (
                abs(candidate.center_y - mean(item.center_y for item in row))
                <= tolerance
            ):
                row.append(candidate)
                break
        else:
            rows.append([candidate])
    selected = max(
        rows,
        key=lambda row: (
            len(
                _resolve_time_axis_candidates(
                    sorted(row, key=lambda item: item.center_x),
                    timezone,
                )
            ),
            len(row),
            mean(item.confidence for item in row),
            mean(item.center_y for item in row),
        ),
    )
    return sorted(selected, key=lambda item: item.center_x)


def _is_calendar_valid_time_tick(text: str, timezone: ZoneInfo) -> bool:
    if _parse_time_tick(text, timezone, None) is not None:
        return True
    partial = _partial_time_tick_parts(text)
    if partial is None:
        return False
    month, day, hour, minute = partial
    return _safe_datetime(2000, month, day, hour, minute, timezone) is not None


def _resolve_time_axis_candidates(
    candidates: list[OcrTextCandidate],
    timezone: ZoneInfo,
) -> list[ParsedTimeTick]:
    if not candidates:
        return []
    explicit = [
        _parse_time_tick(candidate.text, timezone, None) for candidate in candidates
    ]
    anchor_index = next(
        (index for index, timestamp in enumerate(explicit) if timestamp is not None),
        None,
    )
    if anchor_index is None:
        return []

    timestamps: list[datetime | None] = [None] * len(candidates)
    timestamps[anchor_index] = explicit[anchor_index]
    for index in range(anchor_index + 1, len(candidates)):
        timestamps[index] = explicit[index] or _partial_timestamp_after(
            candidates[index].text,
            timestamps[index - 1],
            timezone,
        )
    for index in range(anchor_index - 1, -1, -1):
        timestamps[index] = explicit[index] or _partial_timestamp_before(
            candidates[index].text,
            timestamps[index + 1],
            timezone,
        )

    return [
        ParsedTimeTick(
            raw_text=candidate.text,
            timestamp=timestamp,
            confidence=candidate.confidence,
            center_x=candidate.center_x,
        )
        for candidate, timestamp in zip(candidates, timestamps, strict=True)
        if timestamp is not None
    ]


def _partial_timestamp_after(
    text: str, previous: datetime | None, timezone: ZoneInfo
) -> datetime | None:
    if previous is None:
        return None
    parts = _partial_time_tick_parts(text)
    if parts is None:
        return None
    month, day, hour, minute = parts
    year = previous.year
    timestamp = _safe_datetime(year, month, day, hour, minute, timezone)
    if timestamp is not None and timestamp < previous:
        timestamp = _safe_datetime(year + 1, month, day, hour, minute, timezone)
    return timestamp


def _partial_timestamp_before(
    text: str, following: datetime | None, timezone: ZoneInfo
) -> datetime | None:
    if following is None:
        return None
    parts = _partial_time_tick_parts(text)
    if parts is None:
        return None
    month, day, hour, minute = parts
    year = following.year
    timestamp = _safe_datetime(year, month, day, hour, minute, timezone)
    if timestamp is not None and timestamp > following:
        timestamp = _safe_datetime(year - 1, month, day, hour, minute, timezone)
    return timestamp


def _partial_time_tick_parts(text: str) -> tuple[int, int, int, int] | None:
    normalized = text.strip()
    match = re.search(
        r"(?<!\d)(\d{1,2})[-./](\d{1,2})(?:\s+(\d{1,2}):(\d{2}))?(?!\d)",
        normalized,
    )
    if not match:
        return None
    month, day, hour, minute = match.groups()
    return int(month), int(day), int(hour or 0), int(minute or 0)


def _parse_time_tick(
    text: str, timezone: ZoneInfo, year_hint: int | None
) -> datetime | None:
    normalized = re.sub(
        r"(\d{4}[-./]\d{1,2}[-./]\d{2})(\d{2}:\d{2})", r"\1 \2", text.strip()
    )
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

    short_year = re.search(
        r"(?<!\d)(\d{2})[-./](\d{1,2})[-./](\d{1,2})(?:\s*(\d{1,2}):(\d{2}))?(?!\d)",
        normalized,
    )
    if short_year:
        year, month, day, hour, minute = short_year.groups()
        return _safe_datetime(
            2000 + int(year),
            int(month),
            int(day),
            int(hour or 0),
            int(minute or 0),
            timezone,
        )

    year_only = re.fullmatch(r"\s*(20\d{2})\s*", normalized)
    if year_only:
        return _safe_datetime(int(year_only.group(1)), 1, 1, 0, 0, timezone)

    partial = _partial_time_tick_parts(normalized)
    if partial and year_hint is not None:
        month, day, hour, minute = partial
        return _safe_datetime(
            year_hint,
            month,
            day,
            hour,
            minute,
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
        return (
            DateRange(start_time=start_time, end_time=end_time)
            if end_time > start_time
            else None
        )

    first = fit_ticks[0]
    last = fit_ticks[-1]
    x_delta = last.center_x - first.center_x
    if abs(x_delta) < 1:
        start_time = min(tick.timestamp for tick in ticks)
        end_time = max(tick.timestamp for tick in ticks)
        return (
            DateRange(start_time=start_time, end_time=end_time)
            if end_time > start_time
            else None
        )

    seconds_per_pixel = (last.timestamp - first.timestamp).total_seconds() / x_delta
    chart_left_x = image_width * _CHART_LEFT_X_RATIO
    chart_right_x = image_width * _CHART_RIGHT_X_RATIO
    inferred_start = first.timestamp - timedelta(
        seconds=(first.center_x - chart_left_x) * seconds_per_pixel
    )
    rightmost_tick_x = max(tick.center_x for tick in fit_ticks)
    uses_detected_candle_end = (
        last_candle_x is not None
        and max(chart_left_x, rightmost_tick_x) <= last_candle_x <= chart_right_x
    )
    end_x = chart_right_x
    if uses_detected_candle_end:
        assert last_candle_x is not None
        end_x = last_candle_x
    inferred_end = last.timestamp + timedelta(
        seconds=(end_x - last.center_x) * seconds_per_pixel
    )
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
        end_time += interval_duration(interval)
    if end_time <= start_time:
        return None
    return DateRange(start_time=start_time, end_time=end_time)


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
        interval: interval_duration(interval).total_seconds()
        for interval in CandleInterval
    }
    return min(
        intervals, key=lambda interval: abs(intervals[interval] - seconds_per_candle)
    )


def _inferred_interval_confidence(
    date_range: DateRange,
    candle_count: int | None,
    interval: CandleInterval,
    time_ticks: list[ParsedTimeTick],
) -> float:
    if candle_count is None or candle_count <= 0 or len(time_ticks) < 2:
        return 0.0
    observed_seconds = (
        date_range.end_time - date_range.start_time
    ).total_seconds() / candle_count
    interval_seconds = interval_duration(interval).total_seconds()
    if observed_seconds <= 0 or interval_seconds <= 0:
        return 0.0
    relative_error = abs(observed_seconds - interval_seconds) / interval_seconds
    fit_score = max(0.0, 1.0 - (relative_error / 0.35))
    tick_score = mean(tick.confidence for tick in time_ticks)
    return round(min(0.9, (fit_score * 0.65) + (tick_score * 0.35)), 4)


def _round_to_interval_anchor(
    value: datetime,
    interval: CandleInterval | None,
    anchor: datetime,
) -> datetime:
    if interval is not None:
        duration = interval_duration(interval)
        step_count = round((value - anchor) / duration)
        return anchor + (duration * step_count)
    return _round_to_nearest_hour(value)


def _round_to_nearest_hour(value: datetime) -> datetime:
    discard = timedelta(
        minutes=value.minute, seconds=value.second, microseconds=value.microsecond
    )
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
    directory = Path(debug_dir) / f"ocr-{uuid4().hex}"
    directory.mkdir(parents=True, exist_ok=False)
    height, width = image.shape[:2]
    crops = {
        "top_bar.jpg": image[0 : int(height * _DEBUG_TOP_BAR_BOTTOM_RATIO), 0:width],
        "timeframe_bar.jpg": image[
            int(height * _DEBUG_TIMEFRAME_BAR_TOP_RATIO) : int(
                height * _DEBUG_TIMEFRAME_BAR_BOTTOM_RATIO
            ),
            0:width,
        ],
        "x_axis.jpg": image[
            int(height * _DEBUG_X_AXIS_TOP_RATIO) : int(
                height * _DEBUG_X_AXIS_BOTTOM_RATIO
            ),
            0:width,
        ],
    }
    paths: list[str] = []
    for name, crop in crops.items():
        path = directory / name
        if not cv2.imwrite(str(path), crop):
            raise OSError(f"failed to write OCR debug image: {name}")
        paths.append(str(path))
    return paths
