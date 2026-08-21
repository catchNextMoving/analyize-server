from app.domain.enums import CandleInterval, MINUTE_CANDLE_INTERVALS


SUPPORTED_SHORT_INTERVALS = tuple(
    interval for interval in CandleInterval if interval in MINUTE_CANDLE_INTERVALS
)
SUPPORTED_SHORT_INTERVAL_EXCHANGES = ("BINANCE",)
SUPPORTED_SHORT_INTERVAL_SYMBOLS = ("BTCUSDT", "ETHUSDT")
SUPPORTED_SHORT_INTERVAL_MARKET_TYPES = ("SPOT", "USD_M_FUTURES")


def is_supported_short_interval_market(
    *,
    interval: CandleInterval,
    exchange: str | None,
    symbol: str,
    market_type: str | None,
) -> bool:
    if interval not in SUPPORTED_SHORT_INTERVALS:
        return True
    return (
        (exchange or "").upper() in SUPPORTED_SHORT_INTERVAL_EXCHANGES
        and symbol.upper() in SUPPORTED_SHORT_INTERVAL_SYMBOLS
        and (market_type or "").upper() in SUPPORTED_SHORT_INTERVAL_MARKET_TYPES
    )
