from dataclasses import dataclass

from app.repositories.market_symbol import MarketSymbol, MarketSymbolRepository


@dataclass(frozen=True)
class ResolvedMarketSymbol:
    requested_symbol: str
    symbol: str
    asset_class: str
    market_type: str | None
    exchange: str | None
    base_asset: str | None
    quote_asset: str | None
    instrument_type: str
    data_provider: str | None
    listing_id: str | None
    is_inferred: bool = False
    is_ambiguous: bool = False


class MarketSymbolResolver:
    def __init__(self, repository: MarketSymbolRepository) -> None:
        self.repository = repository

    def resolve(
        self,
        symbol: str,
        market_type_hint: str | None = None,
        exchange_hint: str | None = None,
    ) -> ResolvedMarketSymbol:
        normalized_symbol = _normalize_symbol(symbol)
        exact_matches = self.repository.find_by_symbol(normalized_symbol)
        if exact_matches:
            return _resolved_from_market_symbol(
                requested_symbol=normalized_symbol,
                market_symbol=_choose_best_match(exact_matches, market_type_hint, exchange_hint),
                is_inferred=False,
            )

        base_matches = self.repository.find_by_base_asset(normalized_symbol)
        if base_matches:
            chosen = _choose_best_match(base_matches, market_type_hint, exchange_hint)
            return _resolved_from_market_symbol(
                requested_symbol=normalized_symbol,
                market_symbol=chosen,
                is_inferred=True,
                is_ambiguous=len(base_matches) > 1,
            )

        return _fallback_from_symbol(normalized_symbol, market_type_hint, exchange_hint)


_QUOTE_PRIORITY = {
    "USDT": 0,
    "USDC": 1,
    "USD": 2,
    "FDUSD": 3,
    "BUSD": 4,
    "BTC": 5,
    "ETH": 6,
}
_MARKET_TYPE_PRIORITY = {
    "USD_M_FUTURES": 0,
    "SPOT": 1,
    "COIN_M_FUTURES": 2,
}
_CRYPTO_QUOTES = tuple(_QUOTE_PRIORITY)


def _choose_best_match(
    matches: list[MarketSymbol],
    market_type_hint: str | None,
    exchange_hint: str | None,
) -> MarketSymbol:
    normalized_market_type_hint = market_type_hint.upper() if market_type_hint else None
    normalized_exchange_hint = _normalize_exchange(exchange_hint) if exchange_hint else None

    return sorted(
        matches,
        key=lambda match: (
            0 if normalized_market_type_hint and (match.market_type or "").upper() == normalized_market_type_hint else 1,
            0 if normalized_exchange_hint and _normalize_exchange(match.exchange) == normalized_exchange_hint else 1,
            _QUOTE_PRIORITY.get((match.quote_asset or _infer_quote_asset(match.symbol) or "").upper(), 99),
            _MARKET_TYPE_PRIORITY.get((match.market_type or "").upper(), 99),
            match.symbol,
        ),
    )[0]


def _resolved_from_market_symbol(
    requested_symbol: str,
    market_symbol: MarketSymbol,
    is_inferred: bool,
    is_ambiguous: bool = False,
) -> ResolvedMarketSymbol:
    exchange = _normalize_exchange(market_symbol.exchange) or "BINANCE"
    market_type = (market_symbol.market_type or _infer_market_type(market_symbol.symbol)).upper()
    symbol = market_symbol.symbol.upper()
    quote_asset = market_symbol.quote_asset or _infer_quote_asset(symbol)
    return ResolvedMarketSymbol(
        requested_symbol=requested_symbol,
        symbol=symbol,
        asset_class=_asset_class(exchange, symbol),
        market_type=market_type,
        exchange=exchange,
        base_asset=market_symbol.base_asset,
        quote_asset=quote_asset,
        instrument_type=_instrument_type(market_type),
        data_provider=exchange.lower(),
        listing_id=_listing_id(exchange, market_type, symbol),
        is_inferred=is_inferred,
        is_ambiguous=is_ambiguous,
    )


def _fallback_from_symbol(
    symbol: str,
    market_type_hint: str | None,
    exchange_hint: str | None,
) -> ResolvedMarketSymbol:
    inferred_market_type = _infer_market_type(symbol)
    exchange = _normalize_exchange(exchange_hint)
    if exchange is None and inferred_market_type is not None:
        exchange = "BINANCE"
    market_type = (market_type_hint or inferred_market_type)
    market_type = market_type.upper() if market_type else None
    asset_class = _asset_class(exchange, symbol)
    return ResolvedMarketSymbol(
        requested_symbol=symbol,
        symbol=symbol,
        asset_class=asset_class,
        market_type=market_type,
        exchange=exchange,
        base_asset=_infer_base_asset(symbol),
        quote_asset=_infer_quote_asset(symbol),
        instrument_type=_instrument_type(market_type),
        data_provider=exchange.lower() if exchange else None,
        listing_id=(
            _listing_id(exchange, market_type, symbol)
            if asset_class == "crypto" and exchange and market_type
            else None
        ),
    )


def _listing_id(exchange: str, market_type: str, symbol: str) -> str:
    exchange_slug = exchange.lower()
    market_slug = {
        "USD_M_FUTURES": "perp",
        "COIN_M_FUTURES": "coinm-perp",
        "SPOT": "spot",
    }.get(market_type.upper(), market_type.lower().replace("_", "-"))
    return f"{exchange_slug}-{market_slug}-{symbol.lower()}"


def _asset_class(exchange: str | None, symbol: str) -> str:
    if exchange and _normalize_exchange(exchange) in {"BINANCE", "BYBIT", "OKX", "UPBIT", "BITHUMB", "COINBASE"}:
        return "crypto"
    if _infer_quote_asset(symbol):
        return "crypto"
    return "unknown"


def _infer_market_type(symbol: str) -> str | None:
    quote_asset = _infer_quote_asset(symbol)
    if quote_asset in {"USDT", "USDC", "FDUSD", "BUSD"}:
        return "USD_M_FUTURES"
    if quote_asset == "USD":
        return "COIN_M_FUTURES"
    return None


def _infer_base_asset(symbol: str) -> str | None:
    quote_asset = _infer_quote_asset(symbol)
    if quote_asset is None:
        return symbol
    return symbol[: -len(quote_asset)]


def _infer_quote_asset(symbol: str) -> str | None:
    normalized = symbol.upper()
    for quote_asset in _CRYPTO_QUOTES:
        if normalized.endswith(quote_asset) and len(normalized) > len(quote_asset):
            return quote_asset
    return None


def _instrument_type(market_type: str | None) -> str:
    if market_type == "SPOT":
        return "spot"
    if market_type == "USD_M_FUTURES":
        return "perpetual"
    if market_type == "COIN_M_FUTURES":
        return "futures"
    return "unknown"


def _normalize_symbol(symbol: str) -> str:
    return symbol.strip().replace("/", "").replace("-", "").replace("_", "").upper()


def _normalize_exchange(exchange: str | None) -> str | None:
    if exchange is None:
        return None
    normalized = exchange.strip().replace(" ", "_").upper()
    if normalized in {"BINANCE", "BINANCE_FUTURES"}:
        return "BINANCE"
    if normalized in {"TRADINGVIEW", "TRADING_VIEW"}:
        return None
    return normalized or None
