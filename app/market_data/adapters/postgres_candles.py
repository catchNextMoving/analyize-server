from datetime import datetime
from typing import Any

from app.adapters.postgres import PostgresConnectionFactory
from app.market_data.models import Candle
from app.shared.enums import CandleInterval
from app.shared.external_io import (
    RepositoryInvalidResponse,
    RepositoryResultLimitExceeded,
)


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

        def read(connection: Any) -> list[dict[str, Any]]:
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
            return rows

        rows = self.connection_factory.run_read(
            read,
            operation_name="market_data_get_candles",
        )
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
