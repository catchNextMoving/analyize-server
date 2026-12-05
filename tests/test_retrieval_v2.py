from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest

from app.adapters.postgres import PostgresConnectionFactory
from app.candle_features.models import FEATURE_VERSION, WindowFeature
from app.core.config import Settings
from app.shared.enums import CandleInterval, ProductForm
from app.shared.external_io import RepositoryTimeout, RepositoryUnavailable
from app.similarity_search.adapters.postgres import PostgresCandidateSearchRepository
from app.similarity_search.adapters.postgres_fusion import fuse_rows
from app.similarity_search.adapters.postgres_v2 import (
    PostgresV2CandidateSearchRepository,
)
from app.similarity_search.models import SearchOptions
from app.similarity_search.ports import SearchIndexNotReadyError
from app.similarity_search.retrieval_policy import (
    candidate_window_sizes,
    resampled_query,
    shifted_price_vectors,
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
    repository = PostgresV2CandidateSearchRepository(_Factory(connection))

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
        "from chart_window_feature_fixed_12 feature"
    ) < search_sql.index("limit %s")
    assert "feature.embedding as feature_embedding" in search_sql
    assert search_sql.index(
        "price_candidates.feature_embedding::text"
    ) > search_sql.index("limit %s")
    assert not any(
        token in search_sql.lower() for token in ("create ", "alter ", "set_config")
    )
    assert search_sql.count("%s") == len(search_params)
    assert len(search_params[0].strip("[]").split(",")) == 12
    assert len(candidates) == 1
    assert candidates[0].persisted_feature is not None
    assert candidates[0].persisted_feature.dimension == 48
    assert "candle.close_time > candle.open_time" in connection.calls[-1][0]


def test_v2_applies_all_filters_before_ann_limit_and_outer_projection() -> None:
    # The named listing has more consecutive hours than the exhaustive budget.
    listing = dict(
        market_symbol_id=1,
        symbol="BTCUSDT",
        exchange="BINANCE",
        market_type="USD_M_FUTURES",
        history_interval="1h",
        first_open=START,
        last_open=START + timedelta(days=200) - timedelta(hours=1),
    )
    keys = [{"open_time": START + timedelta(hours=i)} for i in range(3212)]
    connection = _Connection([[listing], keys, [], []])
    repository = PostgresV2CandidateSearchRepository(_Factory(connection))
    options = SearchOptions(
        candidate_intervals=(CandleInterval.ONE_HOUR,),
        market_types=("USD_M_FUTURES",),
        asset_classes=("crypto",),
        instrument_types=("perpetual_future",),
        product_forms=(ProductForm.DERIVATIVE,),
        include_symbols=("BTCUSDT",),
        exclude_symbols=("ETHUSDT",),
        start_time_from=START,
        end_time_to=START + timedelta(days=200),
        min_avg_quote_volume=100,
        min_max_quote_volume=200,
        min_total_quote_volume=300,
        min_volume_spike_ratio=2,
    )

    assert repository.search(_feature(), CandleInterval.ONE_HOUR, options) == []

    sql, _ = connection.calls[2]
    candidate_stage, outer_stage = sql.split("limit %s", maxsplit=1)
    assert (
        "exists (select 1 from chart_window_price_feature_v2_12 period"
        in candidate_stage
    )
    assert "period.window_start_time >= %s" in candidate_stage
    assert "period.window_start_time < %s" in candidate_stage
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
    structure_sql, structure_params = connection.calls[3]
    assert "and feature.interval_code in (%s)" in structure_sql.split("limit %s", 1)[0]
    assert structure_sql.count("%s") == len(structure_params)
    assert "from chart_window_feature_fixed_12 feature" in candidate_stage
    assert "join market_symbol catalog" in candidate_stage
    assert "catalog.asset_class in (%s)" in candidate_stage
    assert "catalog.instrument_type in (%s)" in candidate_stage
    assert "catalog.product_form in (%s)" in candidate_stage
    assert "to_jsonb" not in sql
    assert "lower(coalesce" not in sql
    assert "price_feature.price_embedding <-> %s::vector" in candidate_stage
    assert "order by" in candidate_stage
    assert "chart_window_feature_fixed_12 feature" not in outer_stage
    assert "join market_symbol catalog" not in outer_stage
    assert "where " not in outer_stage.lower()
    assert "limit " not in outer_stage.lower()
    assert "price_candidates.vector_distance" in outer_stage


def test_bounded_period_scores_unindexed_starts_and_reapplies_volume_and_date_filters():
    seed = _candidate_row()
    listing = {
        k: seed[k] for k in ("market_symbol_id", "symbol", "exchange", "market_type")
    }
    rows = _candle_rows() + [
        {
            **_candle_rows()[-1],
            "open_time": START + timedelta(hours=i),
            "close_time": START + timedelta(hours=i + 1),
            "quote_asset_volume": 100,
        }
        for i in (12, 13)
    ]
    connection = _Connection([[listing], [], [], rows])
    repository = PostgresV2CandidateSearchRepository(_Factory(connection))
    options = SearchOptions(
        start_time_from=START,
        end_time_to=START + timedelta(hours=14),
        min_total_quote_volume=150,
    )
    candidates = repository.search(_feature(), CandleInterval.ONE_HOUR, options)
    assert [c.start_time for c in candidates] == [
        START + timedelta(hours=i) for i in (1, 2)
    ]
    assert all(c.end_time <= options.end_time_to for c in candidates)
    assert all("ready limit 0" in sql for sql, _ in connection.calls[1:3])
    assert len({c.candidate_id for c in candidates}) == 2


def test_bounded_period_cannot_bridge_missing_candles_even_if_both_endpoints_fit():
    seed = _candidate_row()
    listing = {
        k: seed[k] for k in ("market_symbol_id", "symbol", "exchange", "market_type")
    }
    rows = _candle_rows()
    rows[6] = {**rows[6], "open_time": rows[6]["open_time"] + timedelta(minutes=5)}
    repository = PostgresV2CandidateSearchRepository(
        _Factory(_Connection([[listing], [], [], rows]))
    )
    options = SearchOptions(
        start_time_from=START, end_time_to=START + timedelta(hours=12)
    )
    assert repository.search(_feature(), CandleInterval.ONE_HOUR, options) == []


def test_bounded_windows_consider_every_eligible_native_length_with_distinct_ids():
    seed = _candidate_row()
    listing = {
        k: seed[k] for k in ("market_symbol_id", "symbol", "exchange", "market_type")
    }
    rows = [
        {
            **_candle_rows()[0],
            "open_time": START + timedelta(hours=i),
            "close_time": START + timedelta(hours=i + 1),
        }
        for i in range(98)
    ]
    connection = _Connection([[listing], [], [], [], [], rows])
    repository = PostgresV2CandidateSearchRepository(_Factory(connection))
    options = SearchOptions(
        start_time_from=START, end_time_to=START + timedelta(hours=98)
    )
    candidates = repository.search(_feature(72), CandleInterval.ONE_HOUR, options)
    assert [
        (size, sum(c.window_size == size for c in candidates)) for size in (72, 96)
    ] == [(72, 27), (96, 3)]
    assert len({c.candidate_id for c in candidates}) == len(candidates)
    assert all(c.persisted_feature and c.vector_distance > 0 for c in candidates)


def test_minute_period_budget_counts_only_supported_listings_for_any_symbol():
    connection = _Connection([[], [], []])
    repository = PostgresV2CandidateSearchRepository(_Factory(connection))
    options = SearchOptions(
        start_time_from=START, end_time_to=START + timedelta(hours=12)
    )
    assert not repository.search(_feature(), CandleInterval.FIVE_MINUTES, options)
    sql, params = connection.calls[0]
    assert "upper(catalog.exchange) = any(%s)" in sql
    assert ["BTCUSDT", "ETHUSDT"] in params
    assert ["SPOT", "USD_M_FUTURES"] in params


@pytest.mark.parametrize(("hours", "minute_only"), [(4, True), (11, True), (12, False)])
def test_all_timeframe_budget_uses_only_intervals_that_fit_the_period(
    hours, minute_only
):
    connection = _Connection([[], [], []])
    options = SearchOptions(
        candidate_intervals=tuple(CandleInterval),
        start_time_from=START,
        end_time_to=START + timedelta(hours=hours),
    )
    PostgresV2CandidateSearchRepository(_Factory(connection)).search(
        _feature(), CandleInterval.ONE_HOUR, options
    )
    sql, _ = connection.calls[0]
    assert ("upper(catalog.exchange) = any(%s)" in sql) == minute_only


@pytest.mark.parametrize(
    ("max_windows", "max_samples", "fits"),
    [(135, 1620, True), (134, 1620, False), (135, 1619, False)],
)
def test_mixed_budget_charges_minute_windows_only_to_supported_listings(
    monkeypatch, max_windows, max_samples, fits
):
    from app.similarity_search.adapters import postgres_bounded_windows as bounded

    monkeypatch.setattr(bounded, "MAX_NATIVE_WINDOWS", max_windows)
    monkeypatch.setattr(bounded, "MAX_NATIVE_SAMPLES", max_samples)
    listings = [
        dict(market_symbol_id=i, exchange="BINANCE", market_type="SPOT", symbol=symbol)
        for i, symbol in enumerate(("BTCUSDT", "LINKUSDT"), 1)
    ]
    connection = _Connection(
        [listings, [], [], []] if fits else [listings, listings, [], []]
    )
    options = SearchOptions(
        candidate_intervals=(CandleInterval.FIVE_MINUTES, CandleInterval.ONE_HOUR),
        start_time_from=START,
        end_time_to=START + timedelta(hours=12),
    )
    PostgresV2CandidateSearchRepository(_Factory(connection)).search(
        _feature(), CandleInterval.ONE_HOUR, options
    )
    assert ("ready limit 0" in connection.calls[1 if fits else 2][0]) == fits
    if fits:
        ids, intervals, *_ = connection.calls[-1][1]
        assert set(zip(ids, intervals, strict=True)) == {
            (1, "5m"),
            (1, "1h"),
            (2, "1h"),
        }


def test_bounded_candle_batches_preserve_listing_identity_across_the_boundary():
    listings = [
        dict(
            market_symbol_id=i,
            symbol=f"COIN{i}",
            exchange="BINANCE",
            market_type="SPOT",
        )
        for i in range(1, 66)
    ]
    first = [{**row, "candidate_index": 64} for row in _candle_rows()]
    connection = _Connection([listings, [], [], first, _candle_rows()])
    repository = PostgresV2CandidateSearchRepository(_Factory(connection))
    options = SearchOptions(
        start_time_from=START, end_time_to=START + timedelta(hours=12)
    )
    results = repository.search(_feature(), CandleInterval.ONE_HOUR, options)
    assert [c.symbol for c in results] == ["COIN64", "COIN65"]


@pytest.mark.parametrize("has_history", [True, False])
def test_bounded_catalog_rechecks_the_full_period_before_falling_back(
    monkeypatch, has_history
):
    from app.similarity_search.adapters import postgres_bounded_windows as bounded

    monkeypatch.setattr(bounded, "MAX_NATIVE_WINDOWS", 2)
    listing = dict(
        market_symbol_id=999, symbol="LINKUSDT", exchange="BINANCE", market_type="SPOT"
    )
    responses = [[{}] * 3, [listing] if has_history else [], [], []]
    if has_history: responses.append(_candle_rows())  # fmt: skip # noqa: E701
    connection = _Connection(responses)
    options = SearchOptions(
        start_time_from=START,
        end_time_to=START + timedelta(hours=12),
        market_types=("SPOT",),
        candidate_intervals=(CandleInterval.ONE_HOUR, CandleInterval.ONE_WEEK),
    )
    results = PostgresV2CandidateSearchRepository(_Factory(connection)).search(
        _feature(), CandleInterval.ONE_HOUR, options
    )
    history_sql, params = connection.calls[1]
    assert "candle.market_symbol_id = catalog.id" in history_sql
    assert "candle.open_time >= %s and candle.open_time < %s" in history_sql
    assert params == (["SPOT"], ["1h"], options.start_time_from, options.end_time_to, 3)
    assert "upper(catalog.market_type)" in history_sql
    assert [candidate.symbol for candidate in results] == (
        ["LINKUSDT"] if has_history else []
    )
    if has_history: assert connection.calls[-1][1][0] == [999]  # fmt: skip # noqa: E701


@pytest.mark.parametrize(
    ("window_cap", "sample_cap", "fits"),
    [(3, 36, True), (2, 36, False), (3, 35, False)],
)
def test_named_history_budget_and_read_bounds_per_interval(
    monkeypatch, window_cap, sample_cap, fits
):
    from app.similarity_search.adapters import postgres_bounded_windows as bounded

    monkeypatch.setattr(bounded, "MAX_NATIVE_WINDOWS", window_cap)
    monkeypatch.setattr(bounded, "MAX_NATIVE_SAMPLES", sample_cap)
    listing = dict(
        market_symbol_id=7, symbol="LINKUSDT", market_type="SPOT", exchange="BINANCE"
    )
    later = START + timedelta(days=1)
    bounds = [
        dict(listing, history_interval="5m", first_open=START, last_open=later),
        dict(
            listing,
            history_interval="1h",
            first_open=START,
            last_open=START + timedelta(hours=11),
        ),
        dict(
            listing,
            history_interval="4h",
            first_open=later,
            last_open=later + timedelta(hours=48),
        ),
        dict(listing, history_interval="1d", first_open=START, last_open=START),
    ]
    probes = (
        []
        if fits
        else [
            [{"open_time": START + timedelta(hours=i)} for i in range(12)],
            [{"open_time": later + timedelta(hours=4 * i)} for i in range(2)],
        ]
    )
    connection = _Connection([bounds, *probes, [], [], []])
    options = SearchOptions(
        start_time_from=START - timedelta(days=365),
        end_time_to=later + timedelta(days=60),
        include_symbols=("LINKUSDT",),
        market_types=("SPOT",),
        candidate_intervals=(
            CandleInterval.FIVE_MINUTES,
            CandleInterval.ONE_HOUR,
            CandleInterval.FOUR_HOURS,
            CandleInterval.ONE_DAY,
        ),
    )
    PostgresV2CandidateSearchRepository(_Factory(connection)).search(
        _feature(), CandleInterval.ONE_HOUR, options
    )
    sql, params = connection.calls[0]
    assert "asc limit 1" in sql and "desc limit 1" in sql
    assert ["LINKUSDT"] in params and ["SPOT"] in params
    assert ("ready limit 0" in connection.calls[1 + len(probes)][0]) == fits
    if fits:
        ids, intervals, starts, ends = connection.calls[-1][1]
        assert ids == [7, 7]
        assert intervals == ["1h", "4h"]
        assert starts == [START, later]
        assert ends == [
            row["last_open"] + timedelta(microseconds=1) for row in bounds[1:3]
        ]


@pytest.mark.parametrize("lower,upper", [(True, False), (False, True), (False, False)])
def test_named_open_history_uses_available_bounds_and_reads_only_returned_keys(
    lower, upper
):
    start = START if lower else None
    end = START + timedelta(hours=12) if upper else None
    row = dict(
        market_symbol_id=3,
        symbol="LINKUSDT",
        exchange="BINANCE",
        market_type="SPOT",
        history_interval="1h",
        first_open=START,
        last_open=START + timedelta(hours=11),
    )
    connection = _Connection([[row], [], [], _candle_rows()])
    options = SearchOptions(
        start_time_from=start,
        end_time_to=end,
        include_symbols=("LINKUSDT",),
        market_types=("SPOT",),
        exclude_symbols=("ETHUSDT",),
    )
    matches = PostgresV2CandidateSearchRepository(_Factory(connection)).search(
        _feature(), CandleInterval.ONE_HOUR, options
    )
    assert [(c.symbol, c.start_time) for c in matches] == [("LINKUSDT", START)]
    sql, params = connection.calls[0]
    assert ("open_time >= %s" in sql) == lower
    assert ("open_time < %s" in sql) == upper
    boundaries = [v for v in (start, end) if v is not None]
    assert params == (
        ["1h"],
        *boundaries,
        *boundaries,
        ["LINKUSDT"],
        ["ETHUSDT"],
        ["SPOT"],
    )
    assert connection.calls[-1][1] == (
        [3],
        ["1h"],
        [START],
        [row["last_open"] + timedelta(microseconds=1)],
    )


@pytest.mark.parametrize(("hours", "fits"), [(127, True), (128, False), (144, False)])
def test_bounded_minute_market_scope_preserves_long_overlapping_windows(hours, fits):
    from app.similarity_search.adapters.postgres_bounded_windows import (
        bounded_listing_scope,
    )

    listings = [
        dict(market_symbol_id=i, exchange="BINANCE", symbol=symbol, market_type=market)
        for i, (symbol, market) in enumerate(
            (s, m) for s in ("BTCUSDT", "ETHUSDT") for m in ("SPOT", "USD_M_FUTURES")
        )
    ]
    frame = CandleInterval.FIFTEEN_MINUTES
    options = SearchOptions(
        candidate_intervals=(frame,),
        start_time_from=START,
        end_time_to=START + timedelta(hours=hours),
    )
    connection = _Connection([listings, listings])
    result = bounded_listing_scope(
        connection, ((144, (frame,)), (120, (frame,))), options
    )
    assert result == (listings if fits else None)


def test_native_windows_split_at_every_internal_gap_and_keep_last_complete_start():
    listing = dict(
        market_symbol_id=4, symbol="LINKUSDT", exchange="BINANCE", market_type="SPOT"
    )
    step = timedelta(hours=1)
    late = START + timedelta(days=200)
    opens = (
        [START + i * step for i in range(12)]
        + [late - timedelta(days=10)]
        + [late + i * step for i in range(13)]
    )
    row = dict(listing, history_interval="1h", first_open=opens[0], last_open=opens[-1])
    keys = [dict(open_time=t) for t in opens]
    candles = [
        dict(_candle_rows()[0], candidate_index=index, open_time=t, close_time=t + step)
        for index, times in [(1, opens[:12]), (2, opens[13:])]
        for t in times
    ]
    conn = _Connection([[row], keys, [], [], candles])
    options = SearchOptions(
        include_symbols=("LINKUSDT",),
        start_time_from=START,
        end_time_to=opens[-1] + step,
    )
    candidates = PostgresV2CandidateSearchRepository(_Factory(conn)).search(
        _feature(), CandleInterval.ONE_HOUR, options
    )
    assert [c.start_time for c in candidates] == [START, late, late + step]
    _, _, starts, ends = conn.calls[-1][1]
    assert starts == [START, late]
    assert ends == [opens[i] + timedelta(microseconds=1) for i in (11, -1)]
    assert "order by open_time limit %s" in conn.calls[1][0]


def test_full_price_lane_probes_both_offsets_and_keeps_unique_native_candidates(
    monkeypatch,
):
    from app.similarity_search.adapters import postgres_v2

    monkeypatch.setattr(postgres_v2, "lane_row_budget", lambda *args: 1)
    original = _candidate_row()
    extra = dict(original, market_symbol_id=2, symbol="ETHUSDT")
    candles = _candle_rows() + [dict(row, candidate_index=2) for row in _candle_rows()]
    connection = _Connection([[original], [original], [extra], [original], candles])
    query = _feature()
    candidates = PostgresV2CandidateSearchRepository(_Factory(connection)).search(
        query, CandleInterval.ONE_HOUR, SearchOptions(market_types=("USD_M_FUTURES",))
    )
    assert [candidate.symbol for candidate in candidates] == ["BTCUSDT", "ETHUSDT"]
    price, first_shift, second_shift, structure, halo = connection.calls
    assert price[0] == first_shift[0] == second_shift[0]
    assert price[1][1:-3] == first_shift[1][1:-3] == second_shift[1][1:-3]
    assert len({call[1][0] for call in (price, first_shift, second_shift)}) == 3
    assert "feature.embedding <->" in structure[0]
    assert halo[1][0] == [1, 2]


def test_shifted_price_vectors_preserve_native_dimension_and_skip_flat_duplicates():
    query = _feature()
    earlier, later = shifted_price_vectors(query)
    assert len(earlier) == len(later) == query.window_size
    assert earlier[:3] == (0.0, 0.0, 0.0)
    assert later[-3:] == (1.0, 1.0, 1.0)
    flat = WindowFeature(
        query.window_size,
        query.dimension,
        query.feature_version,
        [0.5] * query.dimension,
    )
    assert list(shifted_price_vectors(flat)) == []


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

    repository = PostgresV2CandidateSearchRepository(
        _Factory(_Connection(error=UndefinedTable()))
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


class _DatabaseFailure(Exception):
    def __init__(self, sqlstate): self.sqlstate = sqlstate  # fmt: skip


class _RestartConnection:
    def __init__(self, result_sets, fail_at=None, sqlstate="57P01"):
        self.result_sets = list(result_sets)
        self.fail_at = fail_at
        self.sqlstate = sqlstate
        self.query_count = 0
        self.hnsw_settings = 0
        self.closed = False

    def execute(self, sql, params=None):
        if "set_config('hnsw.ef_search'" in sql:
            self.hnsw_settings += 1
            return _Result([])
        if sql.startswith("select set_config"): return _Result([])  # fmt: skip # noqa: E701
        self.query_count += 1
        if self.query_count == self.fail_at: raise _DatabaseFailure(self.sqlstate)  # fmt: skip # noqa: E701
        return _Result(self.result_sets.pop(0))

    def close(self): self.closed = True  # fmt: skip


@pytest.mark.parametrize("fail_at", [1, 2, 3])
def test_v2_replays_all_lanes_and_candle_load_after_connection_failure(fail_at):
    result_sets = [[_candidate_row()], [], _candle_rows()]
    first = _RestartConnection(result_sets, fail_at=fail_at)
    second = _RestartConnection(result_sets)
    remaining = iter([first, second])
    opened = []

    def connect(*_args, **_kwargs):
        connection = next(remaining)
        opened.append(connection)
        return connection

    factory = PostgresConnectionFactory(
        Settings(database_url="postgresql://localhost/test"),
        connector=connect,
        database_error_type=_DatabaseFailure,
    )
    repository = PostgresV2CandidateSearchRepository(factory, hnsw_ef_search=200)
    results = repository.search(_feature(), CandleInterval.ONE_HOUR, SearchOptions())

    assert len(results) == 1
    assert len(opened) == 2
    assert first.closed and second.closed
    assert first.hnsw_settings == second.hnsw_settings == 1
    assert second.query_count == 3
    assert len(results[0].candles) == 12


@pytest.mark.parametrize(
    ("sqlstate", "error"),
    [
        ("57014", RepositoryTimeout),
        ("42P01", SearchIndexNotReadyError),
        ("42703", SearchIndexNotReadyError),
        ("42601", RepositoryUnavailable),
    ],
)
def test_v2_does_not_retry_timeouts_or_permanent_database_failures(sqlstate, error):
    connection = _RestartConnection([], fail_at=1, sqlstate=sqlstate)
    opened = []

    def connect(*_args, **_kwargs):
        opened.append(connection)
        return connection

    factory = PostgresConnectionFactory(
        Settings(database_url="postgresql://localhost/test"),
        connector=connect,
        database_error_type=_DatabaseFailure,
    )
    repository = PostgresV2CandidateSearchRepository(factory)
    with pytest.raises(error): repository.search(_feature(), CandleInterval.ONE_HOUR, SearchOptions())  # fmt: skip # noqa: E701
    assert len(opened) == 1
    assert connection.closed


def test_v2_stops_after_one_connection_retry():
    opened = []

    def connect(*_args, **_kwargs):
        connection = _RestartConnection([], fail_at=1)
        opened.append(connection)
        return connection

    factory = PostgresConnectionFactory(
        Settings(database_url="postgresql://localhost/test"),
        connector=connect,
        database_error_type=_DatabaseFailure,
    )
    repository = PostgresV2CandidateSearchRepository(factory)
    with pytest.raises(RepositoryUnavailable): repository.search(_feature(), CandleInterval.ONE_HOUR, SearchOptions())  # fmt: skip # noqa: E701
    assert len(opened) == 2
    assert all(connection.closed for connection in opened)
