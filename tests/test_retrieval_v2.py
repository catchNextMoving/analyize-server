from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest

from app.patterns.models import FEATURE_VERSION, WindowFeature
from app.shared.enums import CandleInterval, ProductForm
from app.similarity_search.adapters.postgres import PostgresCandidateSearchRepository
from app.similarity_search.models import SearchOptions
from app.similarity_search.ports import SearchIndexNotReadyError
from app.similarity_search.retrieval_policy import (
    candidate_window_sizes,
    fuse_rows,
    resampled_query,
)

START = datetime(2024, 1, 1, tzinfo=timezone.utc)


class _Result:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows


class _Connection:
    def __init__(self, result_sets=None, error=None):
        self.result_sets = list(result_sets or [])
        self.error = error
        self.calls = []

    def execute(self, sql, params):
        self.calls.append((sql, params))
        if self.error is not None:
            raise self.error
        return _Result(self.result_sets.pop(0))


class _Factory:
    def __init__(self, connection):
        self.connection = connection

    @contextmanager
    def connect(self):
        yield self.connection

    def run_read(self, operation, *, operation_name):
        return operation(self.connection)


def _feature(size=12):
    return WindowFeature(
        size,
        size * 4,
        FEATURE_VERSION,
        [
            value
            for index in range(size)
            for value in (index / max(1, size - 1), 0.2, 0.1, 0.1)
        ],
    )


def _candidate_row():
    return {
        "market_symbol_id": 1,
        "exchange": "BINANCE",
        "market_type": "USD_M_FUTURES",
        "symbol": "BTCUSDT",
        "interval_code": "1h",
        "window_size": 12,
        "window_start_time": START,
        "window_end_time": START + timedelta(hours=12),
        "feature_version": FEATURE_VERSION,
        "feature_embedding": "[" + ",".join("0" for _ in range(48)) + "]",
        "vector_distance": 0.1,
    }


def _candle_rows():
    return [
        {
            "candidate_index": 1,
            "open_time": START + timedelta(hours=index),
            "close_time": START + timedelta(hours=index + 1),
            "open_price": 100 + index,
            "high_price": 102 + index,
            "low_price": 99 + index,
            "close_price": 101 + index,
            "volume": 1,
            "quote_asset_volume": 10,
        }
        for index in range(12)
    ]


def test_v2_uses_price_sidecar_and_joins_fixed_feature_by_complete_pk() -> None:
    connection = _Connection([[_candidate_row()], [], _candle_rows()])
    repository = PostgresCandidateSearchRepository(
        _Factory(connection), pipeline_version="v2"
    )

    candidates = repository.search(_feature(), CandleInterval.ONE_HOUR, SearchOptions())

    search_sql, search_params = connection.calls[0]
    assert "with price_candidates as materialized" in search_sql
    assert "chart_window_price_feature_v2_12 price_feature" in search_sql
    assert "chart_window_feature_fixed_12 feature" in search_sql
    assert "feature.market_symbol_id = price_feature.market_symbol_id" in search_sql
    assert "feature.interval_code = price_feature.interval_code" in search_sql
    assert "feature.window_start_time = price_feature.window_start_time" in search_sql
    assert "feature.feature_version = price_feature.feature_version" in search_sql
    assert "price_feature.price_embedding <-> %s::vector" in search_sql
    assert "price_feature.feature_version = %s" in search_sql
    assert "price_feature.interval_code in (%s)" in search_sql
    assert search_sql.index(
        "join chart_window_feature_fixed_12 feature"
    ) < search_sql.index("limit %s")
    assert "feature.embedding::text as feature_embedding" in search_sql
    assert "price_candidates.feature_embedding" in search_sql
    assert not any(
        token in search_sql.lower() for token in ("create ", "alter ", "set_config")
    )
    assert search_sql.count("%s") == len(search_params)
    assert len(search_params[0].strip("[]").split(",")) == 12
    assert len(candidates) == 1
    assert candidates[0].persisted_feature is not None
    assert candidates[0].persisted_feature.dimension == 48


def test_v2_applies_all_filters_before_ann_limit_and_outer_projection() -> None:
    connection = _Connection([[], []])
    repository = PostgresCandidateSearchRepository(
        _Factory(connection), pipeline_version="v2"
    )
    options = SearchOptions(
        candidate_intervals=(CandleInterval.ONE_HOUR,),
        market_types=("USD_M_FUTURES",),
        asset_classes=("crypto",),
        instrument_types=("perpetual_future",),
        product_forms=(ProductForm.DERIVATIVE,),
        include_symbols=("BTCUSDT",),
        exclude_symbols=("ETHUSDT",),
        start_time_from=START,
        end_time_to=START + timedelta(days=30),
        min_avg_quote_volume=100,
        min_max_quote_volume=200,
        min_total_quote_volume=300,
        min_volume_spike_ratio=2,
    )

    assert repository.search(_feature(), CandleInterval.ONE_HOUR, options) == []

    sql, _ = connection.calls[0]
    candidate_stage, outer_stage = sql.split("limit %s", maxsplit=1)
    pre_limit_conditions = (
        "price_feature.feature_version = %s",
        "price_feature.interval_code in (%s)",
        "upper(price_feature.market_type) in (%s)",
        "price_feature.window_start_time >= %s",
        "price_feature.window_end_time <= %s",
        "upper(price_feature.symbol) not in (%s)",
        "upper(price_feature.symbol) in (%s)",
        "feature.avg_quote_volume >= %s",
        "feature.max_quote_volume >= %s",
        "feature.total_quote_volume >= %s",
        "feature.volume_spike_ratio >= %s",
    )
    for condition in pre_limit_conditions:
        assert condition in candidate_stage
    assert "join chart_window_feature_fixed_12 feature" in candidate_stage
    assert "join market_symbol catalog" in candidate_stage
    assert "catalog.asset_class in (%s)" in candidate_stage
    assert "catalog.instrument_type in (%s)" in candidate_stage
    assert "catalog.product_form in (%s)" in candidate_stage
    assert "to_jsonb" not in sql
    assert "lower(coalesce" not in sql
    assert "price_feature.price_embedding <-> %s::vector" in candidate_stage
    assert "order by" in candidate_stage
    assert "join chart_window_feature_fixed_12 feature" not in outer_stage
    assert "join market_symbol catalog" not in outer_stage
    assert "where " not in outer_stage.lower()
    assert "limit " not in outer_stage.lower()
    assert "price_candidates.vector_distance" in outer_stage


def test_v1_keeps_fixed_four_channel_embedding_query() -> None:
    connection = _Connection([[], []])
    repository = PostgresCandidateSearchRepository(_Factory(connection))

    assert repository.search(_feature(), CandleInterval.ONE_HOUR, SearchOptions()) == []

    sql, params = connection.calls[0]
    assert "chart_window_feature_fixed_12" in sql
    assert "embedding <-> %s::vector" in sql
    assert "chart_window_price_feature_v2" not in sql
    assert len(params[0].strip("[]").split(",")) == 48


def test_missing_v2_sidecar_is_reported_as_index_not_ready() -> None:
    class UndefinedTable(Exception):
        sqlstate = "42P01"

    repository = PostgresCandidateSearchRepository(
        _Factory(_Connection(error=UndefinedTable())), pipeline_version="v2"
    )

    with pytest.raises(SearchIndexNotReadyError, match="sidecar"):
        repository.search(_feature(), CandleInterval.ONE_HOUR, SearchOptions())


def test_retrieval_resamples_channels_and_fuses_lanes_by_rank() -> None:
    assert candidate_window_sizes(_feature(96)) == (96, 72, 120)
    resampled = resampled_query(_feature(96), 72)
    assert len(resampled.vector[::4]) == 72
    first = {**_candidate_row(), "market_symbol_id": 1}
    second = {**_candidate_row(), "market_symbol_id": 2}
    third = {**_candidate_row(), "market_symbol_id": 3}
    assert [
        row["market_symbol_id"]
        for row in fuse_rows([[first, second], [first, third]], 3)
    ] == [1, 2, 3]
