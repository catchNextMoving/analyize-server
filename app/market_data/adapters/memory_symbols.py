from app.market_data.models import MarketSymbol
from app.market_data.policy import normalize_exchange


class InMemoryMarketSymbolRepository:
    def __init__(self, symbols: list[MarketSymbol] | None = None) -> None:
        self.symbols = symbols or [
            MarketSymbol(
                symbol="BTCUSDT",
                market_type="USD_M_FUTURES",
                exchange="BINANCE",
                base_asset="BTC",
                quote_asset="USDT",
                status="TRADING",
            ),
            MarketSymbol(
                symbol="BTCUSDC",
                market_type="SPOT",
                exchange="BINANCE",
                base_asset="BTC",
                quote_asset="USDC",
                status="TRADING",
            ),
            MarketSymbol(
                symbol="BTCUSD",
                market_type="COIN_M_FUTURES",
                exchange="BINANCE",
                base_asset="BTC",
                quote_asset="USD",
                status="TRADING",
            ),
            MarketSymbol(
                symbol="ETHUSDT",
                market_type="USD_M_FUTURES",
                exchange="BINANCE",
                base_asset="ETH",
                quote_asset="USDT",
                status="TRADING",
            ),
        ]

    def find_by_symbol(
        self, symbol: str, *, exchange: str | None = None
    ) -> list[MarketSymbol]:
        normalized = symbol.upper()
        venue = normalize_exchange(exchange)
        return [
            market_symbol
            for market_symbol in self.symbols
            if market_symbol.symbol.upper() == normalized
            and (venue is None or normalize_exchange(market_symbol.exchange) == venue)
        ]

    def find_by_base_asset(
        self, base_asset: str, *, exchange: str | None = None
    ) -> list[MarketSymbol]:
        normalized = base_asset.upper()
        venue = normalize_exchange(exchange)
        return [
            market_symbol
            for market_symbol in self.symbols
            if (market_symbol.base_asset or "").upper() == normalized
            and (venue is None or normalize_exchange(market_symbol.exchange) == venue)
        ]
