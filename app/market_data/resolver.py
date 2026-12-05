from app.market_data.listings import (
    instrument_type_for_market_type,
    listing_id_for_market,
    product_form_for_instrument_type,
)
from app.market_data.models import MarketSymbol, ResolvedMarketSymbol
from app.market_data.policy import (
    CRYPTO_QUOTE_ASSETS,
    MARKET_TYPE_PRIORITY,
    USD_SETTLED_QUOTE_ASSETS,
    market_type_rank,
    normalize_exchange,
    quote_asset_rank,
)
from app.market_data.ports import MarketSymbolRepository
from app.shared.enums import ProductForm


def is_stablecoin_pair(symbol: str) -> bool:
    normalized = _normalize_symbol(symbol)
    return any(
        normalized.endswith(quote) and len(normalized) > len(quote)
        for quote in USD_SETTLED_QUOTE_ASSETS
    )


def source_market_types(
    instrument_type: str | None, product_form: ProductForm | None
) -> tuple[str, ...]:
    instrument = (instrument_type or "").strip().lower()
    exact = tuple(
        m
        for m in MARKET_TYPE_PRIORITY
        if instrument_type_for_market_type(m) == instrument
    )
    if exact: return exact  # fmt: skip # noqa: E701
    form = product_form or product_form_for_instrument_type(instrument)
    if form not in (ProductForm.CASH, ProductForm.DERIVATIVE): return ()  # fmt: skip # noqa: E701
    return tuple(
        m
        for m in MARKET_TYPE_PRIORITY
        if product_form_for_instrument_type(instrument_type_for_market_type(m)) == form
    )


class MarketSymbolResolver:
    def __init__(self, repository: MarketSymbolRepository) -> None:
        self.repository = repository

    def resolve(
        self,
        symbol: str,
        market_type_hint: str | None = None,
        exchange_hint: str | None = None,
        *,
        source_markets: tuple[str, ...] = (),
    ) -> ResolvedMarketSymbol:
        normalized_symbol = _normalize_symbol(symbol)

        def compatible(matches):
            return [
                m
                for m in matches
                if not source_markets or (m.market_type or "").upper() in source_markets
            ]

        exchange = normalize_exchange(exchange_hint)
        exact_matches = compatible(
            self.repository.find_by_symbol(normalized_symbol, exchange=exchange)
        )
        if exact_matches:
            return _resolved_from_market_symbol(
                requested_symbol=normalized_symbol,
                market_symbol=_choose_best_match(exact_matches, market_type_hint),
                is_inferred=False,
            )

        base_matches = compatible(
            self.repository.find_by_base_asset(normalized_symbol, exchange=exchange)
        )
        if base_matches:
            chosen = _choose_best_match(base_matches, market_type_hint)
            return _resolved_from_market_symbol(
                requested_symbol=normalized_symbol,
                market_symbol=chosen,
                is_inferred=True,
                is_ambiguous=len(base_matches) > 1,
            )

        if source_markets and market_type_hint not in source_markets:
            inferred = _infer_market_type(normalized_symbol)
            market_type_hint = (
                inferred if inferred in source_markets else source_markets[0]
            )
        return _fallback_from_symbol(normalized_symbol, market_type_hint, exchange_hint)


def _choose_best_match(
    matches: list[MarketSymbol],
    market_type_hint: str | None,
) -> MarketSymbol:
    normalized_market_type_hint = market_type_hint.upper() if market_type_hint else None

    return sorted(
        matches,
        key=lambda match: (
            0
            if normalized_market_type_hint
            and (match.market_type or "").upper() == normalized_market_type_hint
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
    exchange = normalize_exchange(market_symbol.exchange)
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
    exchange = normalize_exchange(exchange_hint)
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
    if exchange and normalize_exchange(exchange) in {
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
