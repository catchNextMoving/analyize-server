import logging
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from app.domain.enums import CandleInterval, ProductForm
from app.domain.models import SearchOptions, WindowFeature
from app.domain.search_policy import (
    SUPPORTED_SHORT_INTERVAL_EXCHANGES,
    SUPPORTED_SHORT_INTERVAL_MARKET_TYPES,
    SUPPORTED_SHORT_INTERVAL_SYMBOLS,
    SUPPORTED_SHORT_INTERVALS,
)
from app.search.candidates import PostgresCandidateSearchRepository


class _FakeResult:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows


class _FakeConnection:
    def __init__(self, result_sets):
        self.result_sets = result_sets
        self.calls = []

    def execute(self, sql, params):
        self.calls.append((sql, params))
        return _FakeResult(self.result_sets[len(self.calls) - 1])


class _FakeConnectionFactory:
    def __init__(self, connection):
        self.connection = connection

    @contextmanager
    def connect(self):
        yield self.connection


def test_postgres_candidate_search_fetches_all_candidate_candles_in_one_batch() -> None:
    start_time = datetime(2024, 1, 1, tzinfo=timezone.utc)
    candidate_rows = [
        _candidate_row(101, "BTCUSDT", start_time, vector_distance=0.1),
        _candidate_row(202, "ETHUSDT", start_time + timedelta(days=1), vector_distance=0.2),
    ]
    candle_rows = [
        *_candle_rows(1, start_time, first_close=101),
        *_candle_rows(2, start_time + timedelta(days=1), first_close=201),
    ]
    connection = _FakeConnection([candidate_rows, candle_rows])
    repository = PostgresCandidateSearchRepository(_FakeConnectionFactory(connection))

    candidates = repository.search(
        query_feature=WindowFeature(
            window_size=12,
            dimension=48,
            feature_version="chart-window-v1",
            vector=[0.0] * 48,
        ),
        interval=CandleInterval.ONE_HOUR,
        options=SearchOptions(top_k=10, candidate_pool_size=100),
    )

    assert len(connection.calls) == 2
    search_sql, _search_params = connection.calls[0]
    assert "case when interval_code = %s then 0 else 1 end" in search_sql
    assert _search_params[-2:] == ("1h", 100)

    batch_sql, batch_params = connection.calls[1]
    assert "from unnest(" in batch_sql
    assert "with ordinality" in batch_sql
    assert "join kline_candle candle" in batch_sql
    assert batch_params == (
        [101, 202],
        ["1h", "1h"],
        [start_time, start_time + timedelta(days=1)],
        [start_time + timedelta(hours=12), start_time + timedelta(days=1, hours=12)],
    )
    assert [candidate.symbol for candidate in candidates] == ["BTCUSDT", "ETHUSDT"]
    assert [[candle.close for candle in candidate.candles] for candidate in candidates] == [
        [float(value) for value in range(101, 113)],
        [float(value) for value in range(201, 213)],
    ]


def test_postgres_candidate_search_excludes_incomplete_candle_windows(
    caplog,
) -> None:
    start_time = datetime(2024, 1, 1, tzinfo=timezone.utc)
    candidate_rows = [
        _candidate_row(101, "BTCUSDT", start_time, vector_distance=0.1),
        _candidate_row(202, "ETHUSDT", start_time + timedelta(days=1), vector_distance=0.2),
    ]
    candle_rows = [
        *_candle_rows(1, start_time, first_close=101),
        *_candle_rows(2, start_time + timedelta(days=1), first_close=201, count=11),
    ]
    connection = _FakeConnection([candidate_rows, candle_rows])
    repository = PostgresCandidateSearchRepository(_FakeConnectionFactory(connection))

    with caplog.at_level(logging.WARNING):
        candidates = repository.search(
            query_feature=WindowFeature(
                window_size=12,
                dimension=48,
                feature_version="chart-window-v1",
                vector=[0.0] * 48,
            ),
            interval=CandleInterval.ONE_HOUR,
            options=SearchOptions(top_k=10, candidate_pool_size=100),
        )

    assert [candidate.symbol for candidate in candidates] == ["BTCUSDT"]
    warning_record = next(
        record
        for record in caplog.records
        if record.getMessage() == "incomplete candidate candle windows excluded"
    )
    assert warning_record.excluded_candidate_count == 1


def test_postgres_candidate_search_skips_batch_query_when_there_are_no_candidates() -> None:
    connection = _FakeConnection([[]])
    repository = PostgresCandidateSearchRepository(_FakeConnectionFactory(connection))

    candidates = repository.search(
        query_feature=WindowFeature(
            window_size=12,
            dimension=48,
            feature_version="chart-window-v1",
            vector=[0.0] * 48,
        ),
        interval=CandleInterval.ONE_HOUR,
        options=SearchOptions(top_k=10, candidate_pool_size=100),
    )

    assert candidates == []
    assert len(connection.calls) == 1


def test_postgres_candidate_search_pushes_product_form_into_legacy_market_filter() -> None:
    connection = _FakeConnection([[]])
    repository = PostgresCandidateSearchRepository(_FakeConnectionFactory(connection))

    repository.search(
        query_feature=WindowFeature(
            window_size=12,
            dimension=48,
            feature_version="chart-window-v1",
            vector=[0.0] * 48,
        ),
        interval=CandleInterval.ONE_HOUR,
        options=SearchOptions(top_k=10, candidate_pool_size=100, product_forms=(ProductForm.CASH,)),
    )

    sql, params = connection.calls[0]
    assert "catalog_json ->> 'product_form'" in sql
    assert "cash" in params


def test_postgres_candidate_search_applies_short_interval_corpus_guard() -> None:
    connection = _FakeConnection([[]])
    repository = PostgresCandidateSearchRepository(_FakeConnectionFactory(connection))

    repository.search(
        query_feature=WindowFeature(
            window_size=12,
            dimension=48,
            feature_version="chart-window-v1",
            vector=[0.0] * 48,
        ),
        interval=CandleInterval.FIVE_MINUTES,
        options=SearchOptions(top_k=10, candidate_pool_size=100),
    )

    sql, params = connection.calls[0]
    assert "interval_code not in (%s, %s, %s)" in sql
    assert "upper(exchange) in (%s)" in sql
    assert "upper(symbol) in (%s, %s)" in sql
    assert "upper(market_type) in (%s, %s)" in sql
    expected_policy_params = (
        *(interval.value for interval in SUPPORTED_SHORT_INTERVALS),
        *SUPPORTED_SHORT_INTERVAL_EXCHANGES,
        *SUPPORTED_SHORT_INTERVAL_SYMBOLS,
        *SUPPORTED_SHORT_INTERVAL_MARKET_TYPES,
    )
    assert params[2 : 2 + len(expected_policy_params)] == expected_policy_params


def _candidate_row(
    market_symbol_id: int,
    symbol: str,
    start_time: datetime,
    vector_distance: float,
) -> dict:
    return {
        "market_symbol_id": market_symbol_id,
        "exchange": "BINANCE",
        "market_type": "USD_M_FUTURES",
        "symbol": symbol,
        "interval_code": "1h",
        "window_size": 12,
        "window_start_time": start_time,
        "window_end_time": start_time + timedelta(hours=12),
        "vector_distance": vector_distance,
    }


def _candle_rows(
    candidate_index: int,
    start_time: datetime,
    first_close: float,
    count: int = 12,
) -> list[dict]:
    return [
        _candle_row(candidate_index, start_time + timedelta(hours=index), first_close + index)
        for index in range(count)
    ]

def _candle_row(candidate_index: int, open_time: datetime, close_price: float) -> dict:
    return {
        "candidate_index": candidate_index,
        "open_time": open_time,
        "close_time": open_time + timedelta(hours=1),
        "open_price": close_price - 1,
        "high_price": close_price + 1,
        "low_price": close_price - 2,
        "close_price": close_price,
        "volume": 10,
        "quote_asset_volume": close_price * 10,
    }
