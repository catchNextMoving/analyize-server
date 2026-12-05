"""Explicit USDT trading pairs in chart labels and candidate exclusions."""

import re
import unicodedata

# Numeric bases and scientific notation in a price label can denote a USDT amount.
_PAIR = r"(?![0-9]+(?:e[0-9]+)?usdt(?![a-z0-9]))[a-z0-9]{1,12}usdt"
USDT_PAIR = re.compile(rf"(?<![a-z0-9]){_PAIR}(?![a-z0-9])", re.IGNORECASE | re.ASCII)
_EXCLUSION = re.compile(
    rf"(?<![a-z0-9])(?P<symbol>{_PAIR}|(?!usdt(?![a-z0-9]))[a-z]{{2,12}}|비트코인|이더리움)"
    r"(?:는|은|를|을|도)?\s*(?:제외|빼고)",
    re.IGNORECASE | re.ASCII,
)
_LIST_MEMBER = re.compile(
    rf"(?<![a-z0-9])(?P<symbol>{_PAIR}|btc|eth|비트코인|이더리움)"
    r"\s*(?:와|과|및|이랑|랑|하고|[,/·&]|\band\b)\s*",
    re.IGNORECASE | re.ASCII,
)
_KOREAN_BASES = {"비트코인": "BTC", "이더리움": "ETH"}


def _exclusion_spans(prompt: str):
    # A list ends at an explicit exclusion. Stop at intervening source or chart text.
    preceding = {m.end(): m for m in _LIST_MEMBER.finditer(prompt)}
    for match in _EXCLUSION.finditer(prompt):
        start = match.start()
        symbols = [match["symbol"]]
        while member := preceding.get(start):
            symbols.append(member["symbol"])
            start = member.start()
        yield start, match.end(), symbols


def without_symbol_exclusions(prompt: str) -> str:
    normalized = unicodedata.normalize("NFKC", prompt)
    pieces = []
    end = 0
    for start, stop, _ in _exclusion_spans(normalized):
        pieces.extend((normalized[end:start], " "))
        end = stop
    return "".join(pieces) + normalized[end:]


def excluded_symbols_in_prompt(prompt: str) -> list[str]:
    excluded = set()
    for _, _, symbols in _exclusion_spans(unicodedata.normalize("NFKC", prompt)):
        for symbol in symbols:
            token = symbol.upper()
            base = _KOREAN_BASES.get(token, token)
            excluded.add(base if base.endswith("USDT") else base + "USDT")
    return sorted(excluded)
