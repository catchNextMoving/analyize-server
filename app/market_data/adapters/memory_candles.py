from datetime import datetime, timedelta, timezone

from app.market_data.intervals import interval_duration
from app.market_data.models import Candle
from app.market_data.policy import normalize_exchange
from app.shared.enums import CandleInterval


class InMemoryMarketDataRepository:
    """Development adapter used until the read-only market database is wired."""

    def get_candles(
        self,
        symbol: str,
        interval: CandleInterval,
        start_time: datetime,
        end_time: datetime,
        *,
        exchange: str | None = None,
        market_type: str | None = None,
    ) -> list[Candle]:
        del market_type
        if normalize_exchange(exchange) not in {None, "BINANCE"}: return []  # fmt: skip # noqa: E701
        if symbol.upper() not in {"BTCUSDT", "ETHUSDT"}:
            return []
        if end_time <= start_time:
            return []

        step = interval_duration(interval)
        candle_count = _fixture_candle_count(start_time, end_time, step)
        return build_fixture_candles(
            symbol=symbol.upper(),
            interval=interval,
            start_time=start_time,
            step=step,
            count=candle_count,
            drift=1.0,
            wave=0.9,
        )


def _fixture_candle_count(
    start_time: datetime, end_time: datetime, step: timedelta
) -> int:
    total_seconds = (end_time - start_time).total_seconds()
    step_seconds = step.total_seconds()
    if total_seconds <= 0 or step_seconds <= 0:
        return 0
    return max(1, min(1000, int(total_seconds // step_seconds)))


def build_fixture_candles(
    symbol: str,
    interval: CandleInterval,
    start_time: datetime | None = None,
    step: timedelta | None = None,
    count: int = 48,
    drift: float = 1.0,
    wave: float = 0.8,
) -> list[Candle]:
    del symbol, interval
    base_time = start_time or datetime(2024, 1, 1, tzinfo=timezone.utc)
    candle_step = step or timedelta(hours=1)
    base_price = 100.0
    candles: list[Candle] = []

    for index in range(count):
        trend = index * drift
        wave_offset = ((index % 8) - 4) * wave
        open_price = base_price + trend + wave_offset
        close_price = open_price + ((index % 5) - 2) * 0.35 + drift * 0.25
        high_price = max(open_price, close_price) + 0.8 + (index % 3) * 0.15
        low_price = min(open_price, close_price) - 0.7 - (index % 4) * 0.1
        open_time = base_time + candle_step * index
        close_time = open_time + candle_step
        volume = 1000.0 + index * 12.0 + (index % 6) * 25.0

        candles.append(
            Candle(
                open_time=open_time,
                close_time=close_time,
                open=open_price,
                high=high_price,
                low=low_price,
                close=close_price,
                volume=volume,
                quote_volume=volume * close_price,
            )
        )

    return candles
