QUOTE_ASSET_PRIORITY = (
    "USDT",
    "USDC",
    "USD",
    "FDUSD",
    "BUSD",
    "BTC",
    "ETH",
)

MARKET_TYPE_PRIORITY = (
    "USD_M_FUTURES",
    "SPOT",
    "COIN_M_FUTURES",
)

CRYPTO_QUOTE_ASSETS = QUOTE_ASSET_PRIORITY
USD_SETTLED_QUOTE_ASSETS = frozenset({"USDT", "USDC", "FDUSD", "BUSD"})

_QUOTE_ASSET_RANK = {
    quote_asset: rank for rank, quote_asset in enumerate(QUOTE_ASSET_PRIORITY)
}
_MARKET_TYPE_RANK = {
    market_type: rank for rank, market_type in enumerate(MARKET_TYPE_PRIORITY)
}


def normalize_exchange(exchange: str | None) -> str | None:
    if exchange is None: return None  # fmt: skip # noqa: E701
    normalized = exchange.strip().replace(" ", "_").upper()
    if normalized == "BINANCE_FUTURES": return "BINANCE"  # fmt: skip # noqa: E701
    if normalized in {"TRADINGVIEW", "TRADING_VIEW"}: return None  # fmt: skip # noqa: E701
    return normalized or None


def quote_asset_rank(value: str | None) -> int:
    return _QUOTE_ASSET_RANK.get((value or "").upper(), len(QUOTE_ASSET_PRIORITY) + 1)


def market_type_rank(value: str | None) -> int:
    return _MARKET_TYPE_RANK.get((value or "").upper(), len(MARKET_TYPE_PRIORITY) + 1)
