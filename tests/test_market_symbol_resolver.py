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


def test_market_symbol_resolver_infers_base_symbol_from_catalog() -> None:
    resolved = MarketSymbolResolver(InMemoryMarketSymbolRepository()).resolve("btc")

    assert resolved.symbol == "BTCUSDT"
    assert resolved.quote_asset == "USDT"
    assert resolved.asset_class == "crypto"
    assert resolved.is_inferred is True


def test_image_venue_must_have_the_displayed_pair_in_the_catalog():
    resolver = MarketSymbolResolver(InMemoryMarketSymbolRepository())
    assert resolver.resolve_image_listing("BTC/USDC", "Deribit", None) is None
    assert resolver.resolve_image_listing("ETH/DAI", "Coinbase", None) is None
    listing = resolver.resolve_image_listing("BTC/USDC", "Binance", None)
    assert listing and listing.listing_id == "binance-spot-btcusdc"


def test_image_pair_without_exchange_requires_exact_catalog_symbol():
    resolver = MarketSymbolResolver(InMemoryMarketSymbolRepository())
    assert resolver.resolve_unique_image_listing("BTC") is None
    assert resolver.resolve_unique_image_listing("BTC/DAI") is None
    listing = resolver.resolve_unique_image_listing(" btc-usdc ")
    assert listing and listing.listing_id == "binance-spot-btcusdc"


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
