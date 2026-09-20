from app.core.config import Settings
from app.market_data.adapters.postgres_symbols import PostgresMarketSymbolRepository


class ScriptedConnection:
    def __init__(self) -> None:
        self.executions = []
        self.rows = []

    def execute(self, sql, params=None):
        self.executions.append((sql, params))
        if "information_schema.columns" in sql:
            self.rows = [
                {"column_name": column}
                for column in (
                    "id",
                    "symbol",
                    "market_type",
                    "status",
                    "exchange_code",
                    "base_symbol",
                    "quote_symbol",
                )
            ]
        else:
            self.rows = [
                {
                    "symbol": "btcusdt",
                    "market_type": "spot",
                    "status": "trading",
                    "exchange_code": "binance",
                    "base_symbol": "btc",
                    "quote_symbol": "usdt",
                }
            ]
        return self

    def fetchall(self):
        return self.rows


class FakeConnectionFactory:
    settings = Settings(database_url="postgresql://localhost/search")

    def __init__(self, connection: ScriptedConnection) -> None:
        self.connection = connection

    def run_read(self, operation, *, operation_name):
        del operation_name
        return operation(self.connection)


def test_postgres_market_symbol_repository_uses_schema_columns_and_normalizes_rows() -> (
    None
):
    connection = ScriptedConnection()
    repository = PostgresMarketSymbolRepository(FakeConnectionFactory(connection))

    exact = repository.find_by_symbol("BTCUSDT")
    by_base = repository.find_by_base_asset("BTC")

    assert exact == by_base
    assert exact[0].symbol == "BTCUSDT"
    assert exact[0].market_type == "SPOT"
    assert exact[0].exchange == "BINANCE"
    assert exact[0].base_asset == "BTC"
    assert exact[0].quote_asset == "USDT"
    assert exact[0].status == "TRADING"

    schema_queries = [
        sql
        for sql, _params in connection.executions
        if "information_schema.columns" in sql
    ]
    data_queries = [
        (sql, params)
        for sql, params in connection.executions
        if "information_schema.columns" not in sql
    ]
    assert len(schema_queries) == 1
    assert "exchange_code" in data_queries[0][0]
    assert data_queries[0][1] == ("BTCUSDT",)
    assert "upper(base_symbol) = upper(%s)" in data_queries[1][0]
    assert data_queries[1][1] == ("BTC",)
