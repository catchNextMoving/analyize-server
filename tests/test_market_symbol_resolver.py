from app.market_data.adapters.memory_symbols import InMemoryMarketSymbolRepository
from app.market_data.models import MarketSymbol
from app.market_data.resolver import MarketSymbolResolver


def test_market_symbol_resolver_prefers_catalog_over_hardcoded_usdt() -> None:
    resolver = MarketSymbolResolver(
        InMemoryMarketSymbolRepository(
            [
                MarketSymbol(
                    symbol="BTCUSDC",
                    market_type="SPOT",
                    exchange="BINANCE",
                    base_asset="BTC",
                    quote_asset="USDC",
                    status="TRADING",
                )
            ]
        )
    )

    resolved = resolver.resolve("BTCUSDC")

    assert resolved.symbol == "BTCUSDC"
    assert resolved.quote_asset == "USDC"
    assert resolved.asset_class == "crypto"
    assert resolved.listing_id == "binance-spot-btcusdc"


def test_explicit_source_market_never_uses_an_available_sibling_market():
    catalog = InMemoryMarketSymbolRepository(
        [
            MarketSymbol(
                "ETHUSDT", market_type="SPOT", exchange="BINANCE", base_asset="ETH"
            )
        ]
    )
    resolver = MarketSymbolResolver(catalog)
    for symbol in ("ETHUSDT", "ETH"):
        resolved = resolver.resolve(
            symbol, exchange_hint="BINANCE", source_markets=("USD_M_FUTURES",)
        )
        assert resolved.market_type == "USD_M_FUTURES"


def test_source_venue_applies_to_exact_symbol_and_base_asset_matches():
    catalog = InMemoryMarketSymbolRepository(
        [
            MarketSymbol(
                "BTCUSDT", exchange="BINANCE", market_type="SPOT", base_asset="BTC"
            ),
            MarketSymbol(
                "BTCUSDC", exchange="BYBIT", market_type="SPOT", base_asset="BTC"
            ),
        ]
    )
    resolver = MarketSymbolResolver(catalog)
    for symbol in ("BTC", "BTCUSDC"):
        resolved = resolver.resolve(symbol, exchange_hint="bybit")
        assert (resolved.symbol, resolved.exchange) == ("BTCUSDC", "BYBIT")

    missing = resolver.resolve("BTCUSDT", exchange_hint="OKX", source_markets=("SPOT",))
    assert (missing.symbol, missing.exchange, missing.market_type) == (
        "BTCUSDT",
        "OKX",
        "SPOT",
    )
    for alias in ("Binance Futures", "TradingView", None):
        assert resolver.resolve("BTCUSDT", exchange_hint=alias).exchange == "BINANCE"


def test_market_symbol_resolver_infers_base_symbol_from_catalog() -> None:
    resolved = MarketSymbolResolver(InMemoryMarketSymbolRepository()).resolve("btc")

    assert resolved.symbol == "BTCUSDT"
    assert resolved.quote_asset == "USDT"
    assert resolved.asset_class == "crypto"
    assert resolved.is_inferred is True


def test_market_symbol_resolver_preserves_nullable_external_market_type() -> None:
    resolver = MarketSymbolResolver(
        InMemoryMarketSymbolRepository(
            [
                MarketSymbol(
                    symbol="AAPL",
                    market_type=None,
                    exchange="NASDAQ",
                    status="TRADING",
                )
            ]
        )
    )

    resolved = resolver.resolve("AAPL")

    assert resolved.symbol == "AAPL"
    assert resolved.exchange == "NASDAQ"
    assert resolved.market_type is None
    assert resolved.asset_class == "unknown"
    assert resolved.listing_id is None


def test_market_symbol_resolver_does_not_default_external_catalog_to_binance() -> None:
    resolver = MarketSymbolResolver(
        InMemoryMarketSymbolRepository(
            [
                MarketSymbol(
                    symbol="AAPL",
                    market_type="STOCK",
                    exchange=None,
                    status="TRADING",
                )
            ]
        )
    )

    resolved = resolver.resolve("AAPL")

    assert resolved.exchange is None
    assert resolved.market_type == "STOCK"
    assert resolved.asset_class == "unknown"
    assert resolved.data_provider is None
    assert resolved.listing_id is None
