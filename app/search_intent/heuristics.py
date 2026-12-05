"""Recognize the small local prompt vocabulary; flag all uncovered text.

This is coverage checking, not semantic natural-language interpretation.
Unknown clauses must never silently change filters or ranking weights.
"""

import re
import unicodedata
from datetime import datetime

from app.shared.enums import CandleInterval
from app.shared.symbol_hints import USDT_PAIR, without_symbol_exclusions

_BASE_ALIAS = r"(?<![a-z0-9])(?:btc|eth)(?![a-z0-9])"
_MARKET_TOKENS = (
    (re.compile(r"현물|\bspot\b", re.IGNORECASE), "SPOT"),
    (re.compile(r"선물|\bfutures\b", re.IGNORECASE), "USD_M_FUTURES"),
)
_MARKET_LIST = re.compile(
    r"(?:현물|선물)\s*(?:[·,/&]|과|와|및)\s*(?:현물|선물)(?:\s*(?:둘\s*다|모두))?"
    r"|\b(?:both\s+)?(?:spot|futures)\s*(?:and|[/,&])\s*(?:spot|futures)\b",
    re.IGNORECASE,
)
_MARKET_EXCLUSION = re.compile(
    r"(?:현물|선물|\bspot\b|\bfutures\b)(?:은|는|을|를)?\s*(?:제외|빼고)", re.IGNORECASE
)
_INTERVAL_HINTS = {
    "30m": CandleInterval.THIRTY_MINUTES,
    "15m": CandleInterval.FIFTEEN_MINUTES,
    "5m": CandleInterval.FIVE_MINUTES,
    "1h": CandleInterval.ONE_HOUR,
    "4h": CandleInterval.FOUR_HOURS,
    "1d": CandleInterval.ONE_DAY,
    "3d": CandleInterval.THREE_DAYS,
    "1w": CandleInterval.ONE_WEEK,
    "30분봉": CandleInterval.THIRTY_MINUTES,
    "15분봉": CandleInterval.FIFTEEN_MINUTES,
    "5분봉": CandleInterval.FIVE_MINUTES,
    "1시간봉": CandleInterval.ONE_HOUR,
    "4시간봉": CandleInterval.FOUR_HOURS,
    "3일봉": CandleInterval.THREE_DAYS,
    "일봉": CandleInterval.ONE_DAY,
    "주봉": CandleInterval.ONE_WEEK,
}
_INTERVAL_PATTERNS = tuple(
    (re.compile(r"(?<![a-z0-9])" + re.escape(hint) + r"(?![a-z0-9])"), interval)
    for hint, interval in _INTERVAL_HINTS.items()
)
_NEUTRAL_ENGLISH = frozenset(
    "please find search show me a an the this chart image candle candlestick "
    "similar historically historical window windows segment segments pattern "
    "patterns to for from with and in of between".split()
)
_NEUTRAL_KOREAN = re.compile(
    r"(?>(?:차트|이미지|캔들|구간|패턴|모양)(?:와|과|랑|를|을|의|에서|으로|로)?"
    r"|비슷한|유사한|비슷하게|유사하게|찾아주세요|찾아줘|찾아|주세요"
    r"|검색해주세요|검색해줘|검색|보여주세요|보여줘|보여|보고"
    r"|부탁드립니다|부탁해요|부탁|해줘|해주세요|좀|이|해당|첨부한|첨부된"
    r"|과거|기간|심볼|봉크기|부터|까지|에서|으로|로|와|과|의|를|을|은|는|도|에)+"
)


def extract_local_market_types(prompt: str) -> list[str]:
    return [market for pattern, market in _MARKET_TOKENS if pattern.search(prompt)]


def has_unsupported_local_intent(prompt: str | None) -> bool:
    remaining = unicodedata.normalize("NFKC", prompt or "").lower().strip()
    if not remaining:
        return False

    # A candidate-market exclusion cannot be interpreted as a ticker exclusion.
    if _MARKET_EXCLUSION.search(remaining): return True  # fmt: skip # noqa: E701
    if len(extract_local_market_types(remaining)) == 2:
        remaining, lists = _MARKET_LIST.subn(" ", remaining)
        if not lists or extract_local_market_types(remaining): return True  # fmt: skip # noqa: E701

    # Date literals are supported only as a valid pair, as in metadata extraction.
    dates = list(re.finditer(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)", remaining))
    if len(dates) == 2:
        try:
            start, end = (datetime.fromisoformat(match.group()) for match in dates)
        except ValueError:
            pass
        else:
            if start < end:
                remaining = re.sub(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)", " ", remaining)

    # Consume supported directives as complete phrases, not their individual words.
    remaining = USDT_PAIR.sub(" ", without_symbol_exclusions(remaining))
    patterns = (
        _BASE_ALIAS,
        r"비트코인|이더리움",
        r"선물(?:만)?|현물(?:만)?|\bfutures(?:\s+only)?\b|\bspot(?:\s+only)?\b",
        r"거래량\s*모양(?:도)?|거래량도|가격\s*(?:모양|흐름)|꼬리|변동성",
        r"\b(?:volume\s+shape|price\s+shape|wick|volatility)\b",
    )
    for pattern in patterns:
        remaining = re.sub(pattern, " ", remaining)
    for pattern, _ in _INTERVAL_PATTERNS:
        remaining = pattern.sub(" ", remaining)
    # Delimiters carry no conditions. Numbers, comparisons and other operators do.
    remaining = re.sub(r"""[\s.,!?~:;()\[\]{}'"／/\\-]+""", " ", remaining)
    for token in remaining.split():
        if token in _NEUTRAL_ENGLISH or _NEUTRAL_KOREAN.fullmatch(token):
            continue
        return True
    return False


def extract_local_interval_hint(prompt: str) -> CandleInterval | None:
    for pattern, interval in _INTERVAL_PATTERNS:
        if pattern.search(prompt.lower()):
            return interval
    return None
