import re

from app.chart_interpretation.metadata.chart_metadata_types import OcrTextCandidate
from app.shared.enums import CandleInterval, ProductForm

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
_CANDLE_COUNT_BADGE_MIN_X_RATIO = 0.78
_CANDLE_COUNT_BADGE_MIN_Y_RATIO = 0.25
_CANDLE_COUNT_BADGE_MAX_Y_RATIO = 0.45
_CANDLE_COUNT_BADGE_MIN_VALUE = 12
_CANDLE_COUNT_BADGE_MAX_VALUE = 3000
_CANDLE_COUNT_BADGE_MIN_CONFIDENCE = 0.45


def classify_instrument(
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


def parse_ocr_result(result) -> list[OcrTextCandidate]:
    candidates: list[OcrTextCandidate] = []
    for item in result or []:
        if len(item) < 3:
            continue
        raw_box, text, confidence = item
        try:
            score = float(confidence)
        except TypeError, ValueError:
            score = 0.0
        box = tuple((float(point[0]), float(point[1])) for point in raw_box)
        candidates.append(
            OcrTextCandidate(text=str(text).strip(), confidence=score, box=box)
        )
    return candidates


def candle_count_badge_hint(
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


def symbol_candidates(
    candidates: list[OcrTextCandidate], image_height: int
) -> list[OcrTextCandidate]:
    symbol_pattern = re.compile(r"(?<![A-Z0-9])([A-Z]{2,12}USDT)(?![A-Z0-9])")
    matches: list[OcrTextCandidate] = []
    for candidate in candidates:
        if candidate.center_y > image_height * _SYMBOL_SEARCH_MAX_Y_RATIO:
            continue
        normalized = candidate.text.upper()
        match = symbol_pattern.search(normalized)
        if match is None:
            compact = normalized.replace(" ", "")
            match = symbol_pattern.fullmatch(compact)
        if match:
            matches.append(
                OcrTextCandidate(
                    text=match.group(1),
                    confidence=candidate.confidence,
                    box=candidate.box,
                )
            )
    return sorted(matches, key=lambda item: item.confidence, reverse=True)


def interval_candidates(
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
    exact_interval = parse_interval(candidate.text)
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
        interval = parse_interval(match.group(1))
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


def parse_interval(text: str) -> CandleInterval | None:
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


__all__ = [
    "candle_count_badge_hint",
    "classify_instrument",
    "interval_candidates",
    "parse_interval",
    "parse_ocr_result",
    "symbol_candidates",
]
