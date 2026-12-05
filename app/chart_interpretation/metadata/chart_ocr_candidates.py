import re

from app.chart_interpretation.metadata.chart_metadata_types import OcrTextCandidate
from app.market_data.listings import CRYPTO_EXCHANGES
from app.shared.enums import CandleInterval, ProductForm
from app.shared.symbol_hints import USDT_PAIR

_SOURCE_TITLE_VENUES = CRYPTO_EXCHANGES | {"KRAKEN"}
_SEPARATED_PAIR = re.compile(r"([A-Z0-9]{1,12})\s*[-/]\s*USDT", re.ASCII)
_QUOTE_CAPTIONS = {
    "PRICE",
    "AMOUNT",
    "VALUE",
    "BALANCE",
    "VOLUME",
    "TOTAL",
    "PNL",
    "CHANGE",
    "USDT",
}
_NON_SOURCE_LABEL = re.compile(
    r"(?:COMPARE(?: TO)?|VS\.?|WATCHLIST|INDEX|비교|관심종목|관심 종목|지수)\s*[:：]?",
    re.IGNORECASE,
)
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


def _pair_title(text: str) -> tuple[str, str] | None:
    venue, delimiter, pair = text.strip().upper().replace("：", ":").rpartition(":")
    venue, pair = venue.strip(), pair.strip()
    if delimiter and venue not in _SOURCE_TITLE_VENUES: return None  # fmt: skip # noqa: E701
    separated = _SEPARATED_PAIR.fullmatch(pair)
    if separated:
        base = separated[1]
        if base in _QUOTE_CAPTIONS or re.fullmatch(r"\d+[SMHDW]", base): return None  # fmt: skip # noqa: E701
        pair = base + "USDT"
    if USDT_PAIR.fullmatch(pair): return venue, pair  # fmt: skip # noqa: E701
    return None


def _in_source_title(candidate, height, width):
    return (
        candidate.confidence >= 0.7
        and candidate.center_y <= 0.18 * height
        and (width is None or min(x for x, _ in candidate.box) <= 0.25 * width)
    )


def _has_non_source_prefix(
    candidate: OcrTextCandidate, candidates: list[OcrTextCandidate]
) -> bool:
    left = min(x for x, _ in candidate.box)
    top = min(y for _, y in candidate.box)
    bottom = max(y for _, y in candidate.box)
    for label in candidates:
        if not top <= label.center_y <= bottom: continue  # fmt: skip # noqa: E701
        gap = left - max(x for x, _ in label.box)
        if not -0.25 * (bottom - top) <= gap <= 2 * (bottom - top): continue  # fmt: skip # noqa: E701
        text = label.text.strip()
        if _NON_SOURCE_LABEL.fullmatch(text) or text.endswith((":", "：")): return True  # fmt: skip # noqa: E701
    return False


def qualified_title_exchange(candidates, symbols, image_shape) -> str | None:
    if len(symbols) != 1: return None  # fmt: skip # noqa: E701
    header = symbols[0]
    height, width = image_shape[:2]
    if not _in_source_title(header, height, width): return None  # fmt: skip # noqa: E701
    title = _pair_title(next(c.text for c in candidates if c.box == header.box))
    if title and title[1] == header.text: return title[0] or None  # fmt: skip # noqa: E701
    return None


def classify_instrument(
    candidates: list[OcrTextCandidate], symbol_header: OcrTextCandidate | None = None
) -> tuple[str | None, str | None, ProductForm | None]:
    text = " ".join(candidate.text for candidate in candidates).upper().replace(" ", "")
    equity_markers = ("국내주식", "주식현재가", "코스피", "KOSPI", "코스닥", "KOSDAQ")
    derivative_markers = ("주식선물", "선물", "FUTURES", "옵션", "OPTION")
    if not any(marker in text for marker in equity_markers): return _crypto_title_instrument(candidates, symbol_header)  # fmt: skip # noqa: E701
    if any(marker in text for marker in derivative_markers):
        instrument_type = (
            "stock_future"
            if "옵션" not in text and "OPTION" not in text
            else "stock_option"
        )
        return "equity", instrument_type, ProductForm.DERIVATIVE
    return "equity", "common_stock", ProductForm.CASH


def _crypto_title_instrument(candidates, header):
    if header is None: return None, None, None  # fmt: skip # noqa: E701
    # Bind the market label to the selected ticker. Trading menus and legends
    # elsewhere on the screen may mention both spot and derivatives.
    spot = {"SPOT", "현물"}
    perpetual = {"PERP", "PERPETUAL", "무기한"}
    market_words = spot | perpetual | {"FUTURES", "선물"}
    title = (
        next((c.text for c in candidates if c.box == header.box), "").strip().upper()
    )
    words = title.split()
    if not words or words[0] != header.text or len(words) > 2: return None, None, None  # fmt: skip # noqa: E701
    labels = words[1:]
    right = max(x for x, _ in header.box)
    height = max(y for _, y in header.box) - min(y for _, y in header.box)
    neighbors = sorted(
        (
            c
            for c in candidates
            if c.box != header.box
            and abs(c.center_y - header.center_y) <= height * 0.35
            and c.center_x > right
        ),
        key=lambda c: c.center_x,
    )
    for neighbor in neighbors:
        left = min(x for x, _ in neighbor.box)
        width = max(x for x, _ in neighbor.box) - left
        # OCR pads short label boxes on both sides, especially on scaled images.
        if not -0.25 * width <= left - right <= height: break  # fmt: skip # noqa: E701
        tokens = neighbor.text.strip().upper().split()
        if not market_words.intersection(tokens): break  # fmt: skip # noqa: E701
        if neighbor.confidence < 0.7 or len(tokens) != 1: return None, None, None  # fmt: skip # noqa: E701
        labels.append(tokens[0])
        right = max(x for x, _ in neighbor.box)
    if len(labels) == 1 and labels[0] in spot: return "crypto", "spot_pair", ProductForm.CASH  # fmt: skip # noqa: E701
    if len(labels) == 1 and labels[0] in perpetual: return "crypto", "perpetual_future", ProductForm.DERIVATIVE  # fmt: skip # noqa: E701
    return None, None, None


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
    candidates: list[OcrTextCandidate],
    image_height: int,
    image_width: int | None = None,
) -> list[OcrTextCandidate]:
    matches: list[OcrTextCandidate] = []
    for candidate in candidates:
        if candidate.center_y > image_height * _SYMBOL_SEARCH_MAX_Y_RATIO:
            continue
        normalized = candidate.text.upper()
        leading_label = re.split(r"[:：\s]+", normalized.strip(), maxsplit=1)
        if len(leading_label) == 2 and _NON_SOURCE_LABEL.fullmatch(leading_label[0]): continue  # fmt: skip # noqa: E701
        title = _pair_title(normalized)
        if title and _has_non_source_prefix(candidate, candidates): continue  # fmt: skip # noqa: E701
        separated = re.search(r"[-/]\s*USDT\b", normalized) is not None
        if separated or (title and title[0]):
            if not title or not _in_source_title(candidate, image_height, image_width): continue  # fmt: skip # noqa: E701
            matches.append(
                OcrTextCandidate(
                    text=title[1], confidence=candidate.confidence, box=candidate.box
                )
            )
            continue
        match = USDT_PAIR.search(normalized)
        if match is None:
            compact = normalized.replace(" ", "")
            if any(c.isdigit() for c in compact):
                # Do not turn a caption or a separate amount into a numeric ticker.
                if not re.fullmatch(r"[A-Z0-9]+\s+USDT", normalized.strip()): continue  # fmt: skip # noqa: E701
                if re.fullmatch(r"\d+[MHDW]\s+USDT", normalized.strip()): continue  # fmt: skip # noqa: E701
            match = USDT_PAIR.fullmatch(compact)
        if match:
            matches.append(
                OcrTextCandidate(
                    text=match.group(),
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
