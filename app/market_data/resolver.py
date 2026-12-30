from app.market_data.listings import (
    instrument_type_for_market_type,
    listing_id_for_market,
    product_form_for_instrument_type,
)
from app.market_data.models import MarketSymbol, ResolvedMarketSymbol
from app.market_data.policy import (
    CRYPTO_QUOTE_ASSETS,
    USD_SETTLED_QUOTE_ASSETS,
    market_type_rank,
    quote_asset_rank,
)
from app.market_data.ports import MarketSymbolRepository
from app.shared.enums import ProductForm


class MarketSymbolResolver:
    def __init__(self, repository: MarketSymbolRepository) -> None:
        self.repository = repository

    def resolve_image_listing(
        self, symbol: str, exchange: str, market_type_hint: str | None
    ) -> ResolvedMarketSymbol | None:
        """Look up an observed pair on its source venue without synthesizing a listing."""
        normalized = _normalize_symbol(symbol)
        matches = [
            item
            for item in self.repository.find_by_symbol(normalized)
            if _normalize_exchange(item.exchange) == _normalize_exchange(exchange)
            and item.exchange
        ]
        if not matches: return None  # fmt: skip # noqa: E701
        chosen = _choose_best_match(matches, market_type_hint, exchange)
        return _resolved_from_market_symbol(normalized, chosen, is_inferred=False)

    def resolve_unique_image_listing(
        self,
        symbol: str,
        *,
        instrument_type: str | None = None,
        product_form: ProductForm | None = None,
    ) -> ResolvedMarketSymbol | None:
        """Resolve a pair without a venue using only exact, eligible catalog rows."""
        normalized = _normalize_symbol(symbol)
        matches = [
            item
            for item in self.repository.find_by_symbol(normalized)
            if _matches_image_source(item, instrument_type, product_form)
        ]
        if len(matches) != 1: return None  # fmt: skip # noqa: E701
        return _resolved_from_market_symbol(normalized, matches[0], is_inferred=False)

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
                market_symbol=_choose_best_match(
                    exact_matches, market_type_hint, exchange_hint
                ),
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


def _matches_image_source(
    item: MarketSymbol,
    instrument_type: str | None,
    product_form: ProductForm | None,
) -> bool:
    exchange = _normalize_exchange(item.exchange)
    instrument = instrument_type_for_market_type((item.market_type or "").upper())
    if (
        not exchange
        or exchange == "UNKNOWN"
        or not instrument
        or item.asset_class not in (None, "crypto")
        or _asset_class(exchange, item.symbol) != "crypto"
        or (item.status and item.status.upper() not in {"TRADING", "UNKNOWN"})
    ):
        return False
    form = product_form_for_instrument_type(instrument)
    if product_form not in (None, ProductForm.UNKNOWN, form): return False  # fmt: skip # noqa: E701
    if instrument_type in (None, instrument): return True  # fmt: skip # noqa: E701
    if instrument_type == "perpetual": return instrument == "perpetual_future"  # fmt: skip # noqa: E701
    return (
        instrument_type in {"spot", "cash", "future", "futures", "derivative"}
        and product_form_for_instrument_type(instrument_type) == form
    )


def _choose_best_match(
    matches: list[MarketSymbol],
    market_type_hint: str | None,
    exchange_hint: str | None,
) -> MarketSymbol:
    normalized_market_type_hint = market_type_hint.upper() if market_type_hint else None
    normalized_exchange_hint = (
        _normalize_exchange(exchange_hint) if exchange_hint else None
    )

    return sorted(
        matches,
        key=lambda match: (
            0
            if normalized_market_type_hint
            and (match.market_type or "").upper() == normalized_market_type_hint
            else 1,
            0
            if normalized_exchange_hint
            and _normalize_exchange(match.exchange) == normalized_exchange_hint
            else 1,
            quote_asset_rank(match.quote_asset or _infer_quote_asset(match.symbol)),
            market_type_rank(match.market_type),
            match.symbol,
        ),
    )[0]


def _resolved_from_market_symbol(
    requested_symbol: str,
    market_symbol: MarketSymbol,
    is_inferred: bool,
    is_ambiguous: bool = False,
) -> ResolvedMarketSymbol:
    symbol = market_symbol.symbol.upper()
    inferred_market_type = _infer_market_type(symbol)
    exchange = _normalize_exchange(market_symbol.exchange)
    if exchange is None and inferred_market_type is not None:
        exchange = "BINANCE"
    market_type = market_symbol.market_type or inferred_market_type
    market_type = market_type.upper() if market_type else None
    quote_asset = market_symbol.quote_asset or _infer_quote_asset(symbol)
    asset_class = _asset_class(exchange, symbol)
    return ResolvedMarketSymbol(
        requested_symbol=requested_symbol,
        symbol=symbol,
        asset_class=asset_class,
        market_type=market_type,
        exchange=exchange,
        base_asset=market_symbol.base_asset,
        quote_asset=quote_asset,
        instrument_type=instrument_type_for_market_type(market_type) or "unknown",
        data_provider=exchange.lower() if exchange else None,
        listing_id=(
            listing_id_for_market(
                exchange=exchange, market_type=market_type, symbol=symbol
            )
            if exchange and market_type
            else None
        ),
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
    market_type = market_type_hint or inferred_market_type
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
        instrument_type=instrument_type_for_market_type(market_type) or "unknown",
        data_provider=exchange.lower() if exchange else None,
        listing_id=(
            listing_id_for_market(
                exchange=exchange, market_type=market_type, symbol=symbol
            )
            if asset_class == "crypto" and exchange and market_type
            else None
        ),
    )


def _asset_class(exchange: str | None, symbol: str) -> str:
    if exchange and _normalize_exchange(exchange) in {
        "BINANCE",
        "BYBIT",
        "OKX",
        "UPBIT",
        "BITHUMB",
        "COINBASE",
    }:
        return "crypto"
    if _infer_quote_asset(symbol):
        return "crypto"
    return "unknown"


def _infer_market_type(symbol: str) -> str | None:
    quote_asset = _infer_quote_asset(symbol)
    if quote_asset in USD_SETTLED_QUOTE_ASSETS:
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
    for quote_asset in CRYPTO_QUOTE_ASSETS:
        if normalized.endswith(quote_asset) and len(normalized) > len(quote_asset):
            return quote_asset
    return None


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
