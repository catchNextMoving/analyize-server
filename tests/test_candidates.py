import logging
from datetime import datetime, timedelta, timezone

import pytest

from app.candle_features.models import WindowFeature
from app.shared.enums import CandleInterval, ProductForm
from app.shared.external_io import RepositoryInvalidResponse
from app.similarity_search.adapters.postgres import PostgresCandidateSearchRepository
from app.similarity_search.models import SearchOptions
from app.similarity_search.policy import (
    SUPPORTED_SHORT_INTERVAL_EXCHANGES,
    SUPPORTED_SHORT_INTERVAL_MARKET_TYPES,
    SUPPORTED_SHORT_INTERVAL_SYMBOLS,
    SUPPORTED_SHORT_INTERVALS,
)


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

    def run_read(self, operation, *, operation_name):
        del operation_name
        return operation(self.connection)


def test_postgres_candidate_search_fetches_all_candidate_candles_in_one_batch() -> None:
    start_time = datetime(2024, 1, 1, tzinfo=timezone.utc)
    candidate_rows = [
        _candidate_row(101, "BTCUSDT", start_time, vector_distance=0.1),
        _candidate_row(
            202, "ETHUSDT", start_time + timedelta(days=1), vector_distance=0.2
        ),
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
    assert _search_params[-3:] == ("1h", 100, 0)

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
    assert [
        [candle.close for candle in candidate.candles] for candidate in candidates
    ] == [
        [float(value) for value in range(101, 113)],
        [float(value) for value in range(201, 213)],
    ]


def test_postgres_candidate_search_excludes_incomplete_candle_windows(
    caplog,
) -> None:
    start_time = datetime(2024, 1, 1, tzinfo=timezone.utc)
    candidate_rows = [
        _candidate_row(101, "BTCUSDT", start_time, vector_distance=0.1),
        _candidate_row(
            202, "ETHUSDT", start_time + timedelta(days=1), vector_distance=0.2
        ),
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


def test_postgres_candidate_search_backfills_incomplete_candidate_windows() -> None:
    start_time = datetime(2024, 1, 1, tzinfo=timezone.utc)
    first_page_rows = [
        _candidate_row(
            100 + index,
            f"ASSET{index}USDT",
            start_time + timedelta(days=index),
            vector_distance=0.1 + index / 100,
        )
        for index in range(100)
    ]
    first_page_candles = [
        candle
        for index in range(99)
        for candle in _candle_rows(
            index + 1,
            start_time + timedelta(days=index),
            first_close=101 + index * 20,
        )
    ]
    second_page_start = start_time + timedelta(days=200)
    second_page_rows = [
        _candidate_row(200, "SOLUSDT", second_page_start, vector_distance=0.3)
    ]
    second_page_candles = _candle_rows(1, second_page_start, first_close=501)
    connection = _FakeConnection(
        [
            first_page_rows,
            first_page_candles,
            second_page_rows,
            second_page_candles,
        ]
    )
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

    assert len(candidates) == 100
    assert candidates[-1].symbol == "SOLUSDT"
    assert len(connection.calls) == 4
    assert connection.calls[0][1][-2:] == (100, 0)
    assert connection.calls[2][1][-2:] == (100, 100)


def test_postgres_candidate_search_rejects_invalid_candle_rows() -> None:
    start_time = datetime(2024, 1, 1, tzinfo=timezone.utc)
    candidate_rows = [_candidate_row(101, "BTCUSDT", start_time, vector_distance=0.1)]
    invalid_candle_rows = _candle_rows(1, start_time, first_close=101)
    invalid_candle_rows[0]["high_price"] = None
    connection = _FakeConnection([candidate_rows, invalid_candle_rows])
    repository = PostgresCandidateSearchRepository(_FakeConnectionFactory(connection))

    with pytest.raises(RepositoryInvalidResponse, match="invalid candle row"):
        repository.search(
            query_feature=WindowFeature(
                window_size=12,
                dimension=48,
                feature_version="chart-window-v1",
                vector=[0.0] * 48,
            ),
            interval=CandleInterval.ONE_HOUR,
            options=SearchOptions(top_k=10, candidate_pool_size=100),
        )


def test_postgres_candidate_search_skips_batch_query_when_there_are_no_candidates() -> (
    None
):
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


def test_postgres_candidate_search_pushes_classification_filters_into_catalog() -> None:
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
        options=SearchOptions(
            top_k=10,
            candidate_pool_size=100,
            asset_classes=("equity",),
            instrument_types=("common_stock",),
            product_forms=(ProductForm.CASH,),
        ),
    )

    sql, params = connection.calls[0]
    assert "asset_class in (%s)" in sql
    assert "instrument_type in (%s)" in sql
    assert "product_form in (%s)" in sql
    assert "to_jsonb" not in sql
    assert "equity" in params
    assert "common_stock" in params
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
        _candle_row(
            candidate_index, start_time + timedelta(hours=index), first_close + index
        )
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


def test_postgres_candidate_does_not_infer_missing_catalog_classification() -> None:
    row = _candidate_row(
        101, "BTCUSDT", datetime(2024, 1, 1, tzinfo=timezone.utc), vector_distance=0.1
    )
    row.update(asset_class=None, instrument_type=None, product_form=None)
    connection = _FakeConnection(
        [[row], _candle_rows(1, row["window_start_time"], first_close=101)]
    )
    repository = PostgresCandidateSearchRepository(_FakeConnectionFactory(connection))
    candidate = repository.search(
        WindowFeature(12, 48, "chart-window-v1", [0.0] * 48),
        CandleInterval.ONE_HOUR,
        SearchOptions(),
    )[0]
    assert candidate.listing.asset_class == "unknown"
    assert candidate.listing.instrument_type == "unknown"
    assert candidate.listing.product_form == ProductForm.UNKNOWN


def test_classification_filter_inputs_are_normalized_once() -> None:
    options = SearchOptions(
        asset_classes=(" Equity ",),
        instrument_types=(" COMMON_STOCK ",),
        product_forms=(" CASH ",),
    )
    assert options.asset_classes == ("equity",)
    assert options.instrument_types == ("common_stock",)
    assert options.product_forms == (ProductForm.CASH,)
