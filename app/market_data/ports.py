from datetime import datetime
from typing import Protocol

from app.market_data.models import Candle, MarketSymbol
from app.shared.enums import CandleInterval


class MarketDataRepository(Protocol):
    def get_candles(
        self,
        symbol: str,
        interval: CandleInterval,
        start_time: datetime,
        end_time: datetime,
        *,
        exchange: str | None = None,
        market_type: str | None = None,
    ) -> list[Candle]: ...


class MarketSymbolRepository(Protocol):
    def find_by_symbol(
        self, symbol: str, *, exchange: str | None = None
    ) -> list[MarketSymbol]: ...

    def find_by_base_asset(
        self, base_asset: str, *, exchange: str | None = None
    ) -> list[MarketSymbol]: ...
