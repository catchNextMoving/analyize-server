import re

from app.chart_interpretation.metadata.chart_metadata_types import OcrTextCandidate
from app.shared.enums import CandleInterval, ProductForm

_SYMBOL_SEARCH_MAX_Y_RATIO = 0.30
_QUOTE = r"(?:USDT|USDC|FDUSD|BUSD|USD|DAI|KRW|EUR|GBP|JPY|BTC|ETH)"
_BASE = r"(?=[A-Z0-9]*[A-Z])[A-Z0-9]{1,15}"
_PAIR = re.compile(
    rf"(?<![A-Z0-9])({_BASE})(?:\s+SWAP)?\s*[/_·\-]\s*({_QUOTE})(?![A-Z0-9])"
)
_KRW_MARKET = re.compile(rf"(?<![A-Z0-9])KRW\s*-\s*({_BASE})(?![A-Z0-9])")
_COMPACT_PAIR = re.compile(rf"(?<![A-Z0-9])({_BASE})(USDT|USDC)(?![A-Z0-9])")
_TITLE_PAIR = re.compile(
    rf"(?:[三≡]\s*)?({_BASE})\s*(USDT|USDC|USD)(?:\s+(?:PERP|PERPETUAL))?"
)
_LEGEND = re.compile(
    r"[·•]\s*(\d+(?:[mhdw])?|[DW])\s*[·•]\s*"
    r"(Binance|Coinbase|OKX|Bybit|Bitget|Gate(?:\.io)?|KuCoin|Deribit|MEXC|HTX|Upbit|Bithumb)\b",
    re.IGNORECASE,
)
_INTERVAL_SEARCH_MAX_Y_RATIO = 0.36
_INTERVAL_TOKEN_PATTERN = re.compile(
    r"(?<![.A-Za-z0-9가-힣])"
    r"(\d+(?:day|min|[mhdw]|분봉?|시간봉?|일봉?|주봉?|分[钟鐘]?|小?[时時]|[天日周週])|일봉?|주봉?|월|년|틱|분|초)"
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
    matches: list[OcrTextCandidate] = []
    volume_assets = {
        asset
        for item in candidates
        if item.center_y < image_height * _SYMBOL_SEARCH_MAX_Y_RATIO
        and item.confidence >= 0.8
        and re.search(r"vol|거래|成交", item.text, re.IGNORECASE)
        for asset in re.findall(r"\(([A-Z0-9]{1,15})\)", item.text.upper())
    }
    for candidate in candidates:
        if candidate.center_y > image_height * _SYMBOL_SEARCH_MAX_Y_RATIO:
            continue
        normalized = candidate.text.upper()
        if len(normalized.split()) > 5: continue  # fmt: skip # noqa: E701
        reverse = _KRW_MARKET.search(normalized)
        pair = _PAIR.search(normalized) or _COMPACT_PAIR.search(normalized)
        if not pair: pair = _TITLE_PAIR.fullmatch(normalized.strip())  # fmt: skip # noqa: E701
        symbol = None
        if reverse: symbol = reverse[1] + "KRW"  # fmt: skip # noqa: E701
        elif pair:
            base, quote = pair.groups()
            # A pair-switch icon can be read as a leading 1. Require a second
            # visible label with the exact base before correcting the ticker.
            if (
                base.startswith("1")
                and base not in volume_assets
                and base[1:] in volume_assets
            ):
                base = base[1:]
            symbol = base + quote
        elif "(KRW)" in normalized and candidate.center_y < image_height * 0.15:
            # Bithumb places the base ticker directly below its won-market title.
            line_height = max(y for _, y in candidate.box) - min(
                y for _, y in candidate.box
            )
            adjacent = [
                token.text.strip()
                for token in candidates
                if re.fullmatch(_BASE, token.text.strip())
                and token.confidence >= 0.75
                and 0 < token.center_y - candidate.center_y <= line_height * 2.5
                and abs(token.center_x - candidate.center_x) <= line_height * 2
            ]
            if len(adjacent) == 1: symbol = adjacent[0] + "KRW"  # fmt: skip # noqa: E701
        if symbol:
            matches.append(
                OcrTextCandidate(
                    text=symbol,
                    confidence=candidate.confidence,
                    box=candidate.box,
                )
            )
    return sorted(matches, key=lambda item: item.confidence, reverse=True)


def interval_candidates(
    candidates: list[OcrTextCandidate], image_height: int, image=None
) -> list[OcrTextCandidate]:
    matches: list[OcrTextCandidate] = []
    bottom: list[OcrTextCandidate] = []
    middle: list[OcrTextCandidate] = []
    indonesian = any(
        item.text.strip().casefold()
        in {"harga terakhir", "tertinggi 24j", "terendah 24j"}
        for item in candidates
        if item.center_y < image_height * 0.4
    )
    for candidate in candidates:
        if indonesian and re.fullmatch(r"\d+[jH]", candidate.text):
            suffix = "h" if candidate.text.endswith("j") else "d"
            candidate = OcrTextCandidate(
                candidate.text[:-1] + suffix, candidate.confidence, candidate.box
            )
        if re.search(
            r"\b(?:range|vol(?:ume)?|turnover|high|low)\b|24\s*(?:h|小时|時)[\s\u3400-\u9fff]+\S*",
            candidate.text,
            re.IGNORECASE,
        ):
            continue
        explicit = re.fullmatch(
            r"\s*(\d+[mhdw])\s+Interval\s*[∨⌄v]?\s*", candidate.text, re.IGNORECASE
        )
        if (
            explicit
            and candidate.center_y < image_height * 0.5
            and candidate.confidence >= 0.8
        ):
            value = parse_interval(explicit[1])
            return (
                [OcrTextCandidate(value.value, candidate.confidence, candidate.box)]
                if value
                else []
            )
        if candidate.center_y > image_height * _INTERVAL_SEARCH_MAX_Y_RATIO:
            if candidate.center_y > image_height * 0.80 and re.search(
                "[가-힣]", candidate.text
            ):
                bottom.extend(_interval_token_candidates(candidate))
            elif candidate.center_y < image_height * 0.52:
                middle.extend(_interval_token_candidates(candidate))
            continue
        if candidate.text in {"5", "15", "30", "60", "240"}:
            height = max(y for _, y in candidate.box) - min(y for _, y in candidate.box)
            neighbors = {
                t.text
                for t in candidates
                if abs(t.center_y - candidate.center_y) < height * 0.6
                and abs(t.center_x - candidate.center_x) < height * 14
            }
            if "틱" in neighbors and ({"일", "주"} & neighbors):
                token = parse_interval(candidate.text + "m")
                matches.append(
                    OcrTextCandidate(token.value, candidate.confidence, candidate.box)
                )
        matches.extend(_interval_token_candidates(candidate))
    # A line or time-sharing tab can be selected even with candle intervals beside it.
    for row in (matches, middle):
        if not row: continue  # fmt: skip # noqa: E701
        for candidate in candidates:
            label = candidate.text.strip()
            if label.lower() not in {"line", "time", "分时", "分時", "1旧"}: continue  # fmt: skip # noqa: E701
            height = max(y for _, y in candidate.box) - min(y for _, y in candidate.box)
            if not any(abs(t.center_y - candidate.center_y) < height * .65 for t in row): continue  # fmt: skip # noqa: E701
            # In Chinese timeframe toolbars an OCR common error reads 日 as 旧.
            if label == "1旧":
                if not any(
                    "时" in t.text or "分" in t.text
                    for t in candidates
                    if abs(t.center_y - candidate.center_y) < height * 0.65
                ):
                    continue
                candidate = OcrTextCandidate("1d", candidate.confidence, candidate.box)
            row.append(candidate)
    if not matches:
        for row in (middle, bottom):
            aligned = _timeframe_row(row)
            if aligned:
                matches = aligned
                break
    else:
        matches = _timeframe_row(matches) or matches
    timeframe_bar_matches = [
        candidate
        for candidate in matches
        if image_height * _PREFERRED_TIMEFRAME_BAR_TOP_RATIO
        <= candidate.center_y
        <= image_height * _PREFERRED_TIMEFRAME_BAR_BOTTOM_RATIO
    ]
    if len({item.text for item in timeframe_bar_matches}) >= 2:
        matches = timeframe_bar_matches
    ranked = sorted(
        matches, key=lambda item: _interval_candidate_score(item, image), reverse=True
    )
    if not ranked or parse_interval(ranked[0].text) is None: return []  # fmt: skip # noqa: E701
    if image is not None:
        runner_up = next((item for item in ranked if item.text != ranked[0].text), None)
        if (
            runner_up
            and _interval_candidate_score(ranked[0], image)
            - _interval_candidate_score(runner_up, image)
            < 0.035
        ):
            return []
    return [
        candidate for candidate in ranked if parse_interval(candidate.text) is not None
    ]


def _timeframe_row(candidates: list[OcrTextCandidate]) -> list[OcrTextCandidate]:
    """Keep adjacent toolbar labels on one baseline, excluding quote and volume values."""
    rows: list[list[OcrTextCandidate]] = []
    for item in sorted(candidates, key=lambda value: value.center_y):
        line_height = max(y for _, y in item.box) - min(y for _, y in item.box)
        if not rows or item.center_y - rows[-1][0].center_y > max(
            3, line_height * 0.65
        ):
            rows.append([])
        rows[-1].append(item)
    largest = max(rows, key=lambda row: len({item.text for item in row}), default=[])
    return largest if len({item.text for item in largest}) >= 2 else []


def chart_legend(candidates: list[OcrTextCandidate], height: int):
    """TradingView prints instrument, active resolution and venue on the same line."""
    for candidate in candidates:
        label = candidate.text.upper()
        if candidate.center_y > height * 0.60 or candidate.confidence < 0.70: continue  # fmt: skip # noqa: E701
        if not (_PAIR.search(label) or _COMPACT_PAIR.search(label)): continue  # fmt: skip # noqa: E701
        match = _LEGEND.search(candidate.text)
        if not match: continue  # fmt: skip # noqa: E701
        token = match[1]
        if token.isdigit(): token = {"60": "1h", "240": "4h"}.get(token, token + "m")  # fmt: skip # noqa: E701
        if token in {"D", "W"}: token = "1" + token  # fmt: skip # noqa: E701
        interval = parse_interval(token)
        venue = match[2].upper().removesuffix(".IO")
        selected = (
            OcrTextCandidate(interval.value, candidate.confidence, candidate.box)
            if interval
            else None
        )
        return venue, selected
    return None, None


def _interval_token_candidates(candidate: OcrTextCandidate) -> list[OcrTextCandidate]:
    exact_interval = parse_interval(
        re.sub(r"(?<=[간분일주])[v∨⌄]$", "", candidate.text)
    )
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
        token_left = left + width * (match.start(1) / text_length)
        token_right = left + width * (match.end(1) / text_length)
        interval_candidates.append(
            OcrTextCandidate(
                text=interval.value if interval else match.group(1),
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
    chroma = np.ptp(crop, axis=2)
    color_emphasis = float(np.percentile(chroma, 92)) / 255.0
    # Contrast against the toolbar works on both white and dark themes.
    toolbar = image[top:bottom:2, ::4]
    background = float(np.median(cv2.cvtColor(toolbar, cv2.COLOR_BGR2GRAY)))
    brightness = (
        float(np.percentile(np.abs(gray.astype(float) - background), 92)) / 255.0
    )
    outline = _tab_outline_strength(cv2, np, image, candidate, background)
    underline = _tab_underline_strength(cv2, np, image, candidate)
    return (
        candidate.confidence * _INTERVAL_CONFIDENCE_SCORE_WEIGHT
        + brightness * _INTERVAL_BRIGHTNESS_SCORE_WEIGHT
        + max(outline, underline)
        + color_emphasis * 0.45
    )


def _tab_outline_strength(cv2, np, image, candidate, background: float) -> float:
    """Measure a closed rectangular selection border enclosing this label."""
    xs, ys = zip(*candidate.box, strict=True)
    height = max(4, int(max(ys) - min(ys)))
    x, y = round(candidate.center_x), round(candidate.center_y)
    left, top = max(0, int(min(xs)) - 2 * height), max(0, y - 2 * height)
    region = image[top : y + 2 * height + 1, left : int(max(xs)) + 2 * height + 1]
    if not region.size: return 0.0  # fmt: skip # noqa: E701
    gray = cv2.cvtColor(region, cv2.COLOR_BGR2GRAY)
    edges = (np.abs(gray.astype(float) - background) > 24).astype(np.uint8)
    contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    for contour in contours:
        bx, by, bw, bh = cv2.boundingRect(contour)
        if not (1.15 * height < bh < 3.8 * height and 0.65 * bh < bw < 5 * bh): continue  # fmt: skip # noqa: E701
        if (
            abs(left + bx + bw / 2 - x) > 0.25 * bw
            or abs(top + by + bh / 2 - y) > 0.25 * bh
        ):
            continue
        if bw < max(xs) - min(xs) + 2 or cv2.contourArea(contour) < 0.80 * (bw - 1) * (
            bh - 1
        ):
            continue
        return 0.75
    return 0.0


def _tab_underline_strength(cv2, np, image, candidate) -> float:
    """Find a short, centered selection bar below a label, excluding panel dividers."""
    xs, ys = zip(*candidate.box, strict=True)
    height = max(5, round(max(ys) - min(ys)))
    top = max(0, round(candidate.center_y + height * 0.38))
    strip = image[top : round(candidate.center_y + height * 1.25)]
    if not strip.size: return 0.0  # fmt: skip # noqa: E701
    background = np.median(strip[:, ::5], axis=1, keepdims=True)
    contrast = np.max(np.abs(strip.astype(float) - background), axis=2)
    mask = (contrast > 42).astype(np.uint8)
    bars = cv2.morphologyEx(
        mask, cv2.MORPH_OPEN, np.ones((1, max(5, round(0.7 * height))), np.uint8)
    )
    contours, _ = cv2.findContours(bars, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    for contour in contours:
        x, _, width, thickness = cv2.boundingRect(contour)
        if not max(7, .65 * (max(xs)-min(xs)), .7 * height) <= width <= 5 * height: continue  # fmt: skip # noqa: E701
        if thickness > max(3, .22 * height): continue  # fmt: skip # noqa: E701
        if abs(x + width/2 - candidate.center_x) <= max(2, .22 * width): return 1.10  # fmt: skip # noqa: E701
    return 0.0


def parse_interval(text: str) -> CandleInterval | None:
    if text.strip() == "1M": return None  # fmt: skip # noqa: E701
    normalized = text.strip().lower().replace(" ", "")
    if normalized.endswith("min"): normalized = normalized[:-3] + "m"  # fmt: skip # noqa: E701
    aliases = {
        "5m": CandleInterval.FIVE_MINUTES,
        "15m": CandleInterval.FIFTEEN_MINUTES,
        "30m": CandleInterval.THIRTY_MINUTES,
        "60m": CandleInterval.ONE_HOUR,
        "240m": CandleInterval.FOUR_HOURS,
        "5분": CandleInterval.FIVE_MINUTES,
        "5분봉": CandleInterval.FIVE_MINUTES,
        "15분": CandleInterval.FIFTEEN_MINUTES,
        "15분봉": CandleInterval.FIFTEEN_MINUTES,
        "30분": CandleInterval.THIRTY_MINUTES,
        "30분봉": CandleInterval.THIRTY_MINUTES,
        "60분": CandleInterval.ONE_HOUR,
        "240분": CandleInterval.FOUR_HOURS,
        "5分": CandleInterval.FIVE_MINUTES,
        "15分": CandleInterval.FIFTEEN_MINUTES,
        "30分": CandleInterval.THIRTY_MINUTES,
        "1小时": CandleInterval.ONE_HOUR,
        "1时": CandleInterval.ONE_HOUR,
        "1時": CandleInterval.ONE_HOUR,
        "4时": CandleInterval.FOUR_HOURS,
        "4時": CandleInterval.FOUR_HOURS,
        "4小时": CandleInterval.FOUR_HOURS,
        "1小時": CandleInterval.ONE_HOUR,
        "4小時": CandleInterval.FOUR_HOURS,
        "1天": CandleInterval.ONE_DAY,
        "1日": CandleInterval.ONE_DAY,
        "1周": CandleInterval.ONE_WEEK,
        "1週": CandleInterval.ONE_WEEK,
        "1h": CandleInterval.ONE_HOUR,
        "4h": CandleInterval.FOUR_HOURS,
        "1시간": CandleInterval.ONE_HOUR,
        "1시간봉": CandleInterval.ONE_HOUR,
        "4시간": CandleInterval.FOUR_HOURS,
        "4시간봉": CandleInterval.FOUR_HOURS,
        "1일": CandleInterval.ONE_DAY,
        "1일봉": CandleInterval.ONE_DAY,
        "1주": CandleInterval.ONE_WEEK,
        "1주봉": CandleInterval.ONE_WEEK,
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
