from typing import Any

from app.adapters.postgres import PostgresConnectionFactory
from app.market_data.models import MarketSymbol
from app.market_data.policy import QUOTE_ASSET_PRIORITY, normalize_exchange

_EXCHANGE_COLUMNS = (
    "exchange",
    "exchange_code",
    "exchange_name",
    "venue",
    "data_provider",
)


class PostgresMarketSymbolRepository:
    def __init__(self, connection_factory: PostgresConnectionFactory) -> None:
        self.connection_factory = connection_factory
        self._columns: set[str] | None = None

    def find_by_symbol(
        self, symbol: str, *, exchange: str | None = None
    ) -> list[MarketSymbol]:
        def read(connection: Any) -> list[MarketSymbol]:
            columns = self._market_symbol_columns(connection)
            venue_sql, venue_params = _exchange_filter(columns, exchange)
            rows = connection.execute(
                f"""
                select {_select_clause(columns)}
                from market_symbol
                where upper(symbol) = upper(%s)
                  and {_status_predicate(columns)} {venue_sql}
                order by {_order_clause(columns)}
                limit 10
                """,
                (symbol, *venue_params),
            ).fetchall()
            return [_row_to_market_symbol(row, columns) for row in rows]

        return self.connection_factory.run_read(
            read,
            operation_name="market_symbol_find_by_symbol",
        )

    def find_by_base_asset(
        self, base_asset: str, *, exchange: str | None = None
    ) -> list[MarketSymbol]:
        def read(connection: Any) -> list[MarketSymbol]:
            columns = self._market_symbol_columns(connection)
            venue_sql, venue_params = _exchange_filter(columns, exchange)
            if base_column := _first_existing(
                columns, ("base_asset", "base_symbol", "base")
            ):
                rows = connection.execute(
                    f"""
                    select {_select_clause(columns)}
                    from market_symbol
                    where upper({base_column}) = upper(%s)
                      and {_status_predicate(columns)} {venue_sql}
                    order by {_order_clause(columns)}
                    limit 20
                    """,
                    (base_asset, *venue_params),
                ).fetchall()
            else:
                candidate_symbols = [
                    f"{base_asset.upper()}{quote}" for quote in QUOTE_ASSET_PRIORITY
                ]
                placeholders = ", ".join(["%s"] * len(candidate_symbols))
                rows = connection.execute(
                    f"""
                    select {_select_clause(columns)}
                    from market_symbol
                    where upper(symbol) in ({placeholders})
                      and {_status_predicate(columns)} {venue_sql}
                    order by {_order_clause(columns)}
                    limit 20
                    """,
                    (*candidate_symbols, *venue_params),
                ).fetchall()
            return [_row_to_market_symbol(row, columns) for row in rows]

        return self.connection_factory.run_read(
            read,
            operation_name="market_symbol_find_by_base_asset",
        )

    def _market_symbol_columns(self, connection: Any) -> set[str]:
        if self._columns is not None:
            return self._columns
        rows = connection.execute(
            """
            select column_name
            from information_schema.columns
            where table_schema = current_schema()
              and table_name = 'market_symbol'
            """
        ).fetchall()
        self._columns = {row["column_name"] for row in rows}
        return self._columns


def _select_clause(columns: set[str]) -> str:
    select_columns = ["symbol"]
    for column in (
        "market_type",
        "status",
        "exchange",
        "exchange_code",
        "exchange_name",
        "venue",
        "data_provider",
        "base_asset",
        "base_symbol",
        "base",
        "quote_asset",
        "quote_symbol",
        "quote",
    ):
        if column in columns:
            select_columns.append(column)
    return ", ".join(select_columns)


def _exchange_filter(columns: set[str], exchange: str | None) -> tuple[str, tuple]:
    venue = normalize_exchange(exchange)
    if venue is None: return "", ()  # fmt: skip # noqa: E701
    available = [column for column in _EXCHANGE_COLUMNS if column in columns]
    if not available: return "and false", ()  # fmt: skip # noqa: E701
    value = "coalesce(" + ", ".join(available) + ")"
    aliases = ["BINANCE", "BINANCE_FUTURES"] if venue == "BINANCE" else [venue]
    return f"and replace(upper(trim({value})), ' ', '_') = any(%s)", (aliases,)


def _status_predicate(columns: set[str]) -> str:
    if "status" not in columns:
        return "true"
    return "status in ('TRADING', 'UNKNOWN')"


def _order_clause(columns: set[str]) -> str:
    order_parts = []
    if "market_type" in columns:
        order_parts.append(
            """
            case market_type
                when 'USD_M_FUTURES' then 0
                when 'SPOT' then 1
                when 'COIN_M_FUTURES' then 2
                else 3
            end
            """
        )
    if quote_column := _first_existing(
        columns, ("quote_asset", "quote_symbol", "quote")
    ):
        order_parts.append(
            f"""
            case upper({quote_column})
                when 'USDT' then 0
                when 'USDC' then 1
                when 'USD' then 2
                when 'FDUSD' then 3
                when 'BUSD' then 4
                when 'BTC' then 5
                when 'ETH' then 6
                else 7
            end
            """
        )
    order_parts.append("id" if "id" in columns else "symbol")
    return ", ".join(order_parts)


def _row_to_market_symbol(row: dict[str, Any], columns: set[str]) -> MarketSymbol:
    exchange = _first_value(
        row,
        columns,
        _EXCHANGE_COLUMNS,
    )
    base_asset = _first_value(row, columns, ("base_asset", "base_symbol", "base"))
    quote_asset = _first_value(row, columns, ("quote_asset", "quote_symbol", "quote"))
    return MarketSymbol(
        symbol=str(row["symbol"]).upper(),
        market_type=_optional_upper(row.get("market_type")),
        exchange=_optional_upper(exchange),
        base_asset=_optional_upper(base_asset),
        quote_asset=_optional_upper(quote_asset),
        status=_optional_upper(row.get("status")),
    )


def _first_existing(columns: set[str], candidates: tuple[str, ...]) -> str | None:
    for candidate in candidates:
        if candidate in columns:
            return candidate
    return None


def _first_value(
    row: dict[str, Any], columns: set[str], candidates: tuple[str, ...]
) -> Any | None:
    for candidate in candidates:
        if candidate in columns and row.get(candidate) is not None:
            return row[candidate]
    return None


def _optional_upper(value: Any | None) -> str | None:
    if value is None:
        return None
    normalized = str(value).strip().upper()
    return normalized or None
