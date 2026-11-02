"""Explicit pair aliases for comparing the same underlying chart across markets."""

# Only verified Binance spot/perpetual siblings; arbitrary numeric prefixes are
# part of the asset name and must never be stripped heuristically.
_BINANCE_SHAPE_ALIASES = {
    "1000SHIBUSDT": "SHIBUSDT",
    "1000PEPEUSDT": "PEPEUSDT",
}


def shape_symbol(symbol: str, exchange: str | None) -> str:
    normalized = symbol.strip().upper()
    if (exchange or "").strip().upper() == "BINANCE":
        return _BINANCE_SHAPE_ALIASES.get(normalized, normalized)
    return normalized


def shape_symbol_aliases(symbol: str, exchange: str | None) -> tuple[str, ...]:
    canonical = shape_symbol(symbol, exchange)
    if (exchange or "").strip().upper() != "BINANCE":
        return (canonical,)
    return tuple(
        sorted(
            {
                canonical,
                *(
                    alias
                    for alias, target in _BINANCE_SHAPE_ALIASES.items()
                    if target == canonical
                ),
            }
        )
    )
