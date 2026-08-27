from datetime import datetime, timedelta, timezone
from typing import Any, Protocol

from app.domain.enums import CandleInterval
from app.domain.intervals import interval_duration
from app.domain.models import Candle
from app.external_io import RepositoryInvalidResponse, RepositoryResultLimitExceeded
from app.repositories.postgres import PostgresConnectionFactory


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
        del exchange, market_type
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


class PostgresMarketDataRepository:
    def __init__(self, connection_factory: PostgresConnectionFactory) -> None:
        self.connection_factory = connection_factory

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
        if not exchange or not market_type:
            return []
        with self.connection_factory.connect() as connection:
            rows = connection.execute(
                """
                with target_symbol as (
                    select id
                    from market_symbol
                    where upper(symbol) = upper(%s)
                      and status in ('TRADING', 'UNKNOWN')
                      and upper(coalesce(to_jsonb(market_symbol) ->> 'market_type', '')) = upper(%s)
                      and upper(coalesce(
                            to_jsonb(market_symbol) ->> 'exchange',
                            to_jsonb(market_symbol) ->> 'exchange_code',
                            to_jsonb(market_symbol) ->> 'exchange_name',
                            to_jsonb(market_symbol) ->> 'venue',
                            to_jsonb(market_symbol) ->> 'data_provider',
                            ''
                      )) = upper(%s)
                    order by id
                    limit 1
                )
                select
                    c.open_time,
                    c.close_time,
                    c.open_price,
                    c.high_price,
                    c.low_price,
                    c.close_price,
                    c.volume,
                    c.quote_asset_volume
                from kline_candle c
                join target_symbol s on s.id = c.market_symbol_id
                where c.interval_code = %s
                  and c.open_time >= %s
                  and c.open_time < %s
                order by c.open_time
                limit %s
                """,
                (
                    symbol,
                    market_type,
                    exchange,
                    interval.value,
                    start_time,
                    end_time,
                    self.connection_factory.settings.database_max_source_candles + 1,
                ),
            ).fetchall()
        if len(rows) > self.connection_factory.settings.database_max_source_candles:
            raise RepositoryResultLimitExceeded(
                "source candle query exceeded DATABASE_MAX_SOURCE_CANDLES"
            )
        try:
            return [_row_to_candle(row) for row in rows]
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise RepositoryInvalidResponse(
                "market data repository returned an invalid candle row"
            ) from exc


def _row_to_candle(row: dict[str, Any]) -> Candle:
    return Candle(
        open_time=row["open_time"],
        close_time=row["close_time"],
        open=float(row["open_price"]),
        high=float(row["high_price"]),
        low=float(row["low_price"]),
        close=float(row["close_price"]),
        volume=float(row["volume"] or 0.0),
        quote_volume=(
            float(row["quote_asset_volume"])
            if row["quote_asset_volume"] is not None
            else None
        ),
    )
