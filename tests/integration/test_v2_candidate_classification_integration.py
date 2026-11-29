"""Verify V2 classification semantics against an isolated PostgreSQL schema."""

import os
import uuid
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from psycopg.rows import dict_row

from app.candle_features.models import FEATURE_VERSION
from app.shared.enums import CandleInterval, ProductForm
from app.similarity_search.adapters.postgres_filters import _vector_literal
from app.similarity_search.adapters.postgres_v2_query import _v2_sidecar_query
from app.similarity_search.models import SearchOptions

pytestmark = pytest.mark.integration
START = datetime(2024, 1, 1, tzinfo=timezone.utc)
QUERY = tuple(value for index in range(12) for value in (index / 11, 0.2, 0.1, 0.1))
IDENTITIES = {
    1: ("crypto", "spot_pair", "cash"),
    2: ("crypto", "perpetual_future", "derivative"),
    3: ("equity", "common_stock", "cash"),
    4: ("equity", "etf", "cash"),
    5: ("unknown", "unknown", "unknown"),
}


@pytest.fixture(scope="module")
def v2_catalog():
    url = os.getenv("TEST_DB_URL")
    if not url: pytest.skip("set TEST_DB_URL for PostgreSQL/pgvector V2 tests")  # fmt: skip # noqa: E701
    schema = f"v2_catalog_{uuid.uuid4().hex}"
    connection = psycopg.connect(
        url.removeprefix("jdbc:"),
        user=os.getenv("TEST_DB_USERNAME"),
        password=os.getenv("TEST_DB_PASSWORD"),
        autocommit=True,
        row_factory=dict_row,
    )
    try:
        connection.execute("create extension if not exists vector")
        connection.execute(f"create schema {schema}")
        connection.execute(f"set search_path to {schema}, public")
        connection.execute("set statement_timeout = '20s'")
        connection.execute(
            "create table market_symbol (id bigint primary key, listing_id text, "
            "display_name text, asset_class text, instrument_type text, product_form text, "
            "data_provider text, currency text)"
        )
        connection.execute(
            "create table chart_window_feature_fixed_12 (market_symbol_id bigint, "
            "exchange text, market_type text, symbol text, interval_code text, window_size int, "
            "window_start_time timestamptz, window_end_time timestamptz, feature_version text, "
            "embedding vector(48), price_change_pct float8, volatility float8, "
            "avg_quote_volume float8, max_quote_volume float8, total_quote_volume float8, "
            "volume_spike_ratio float8, volume_trend_slope float8, "
            "primary key(market_symbol_id, interval_code, window_start_time, feature_version))"
        )
        connection.execute(
            "create table chart_window_price_feature_v2_12 (market_symbol_id bigint, "
            "exchange text, market_type text, symbol text, interval_code text, "
            "window_start_time timestamptz, window_end_time timestamptz, "
            "feature_version text, price_embedding vector(12), "
            "primary key(market_symbol_id, interval_code, window_start_time, feature_version)) "
            "partition by list (interval_code)"
        )
        for interval in ("1h", "4h"):
            connection.execute(
                f"create table chart_window_price_feature_v2_12_{interval} "
                f"partition of chart_window_price_feature_v2_12 for values in ('{interval}')"
            )
        for listing, identity in IDENTITIES.items():
            connection.execute(
                "insert into market_symbol values (%s, %s, %s, %s, %s, %s, 'fixture', 'USD')",
                (listing, f"listing-{listing}", f"Asset {listing}", *identity),
            )
            # The closest candidate is unknown even though its venue/market is BINANCE/SPOT.
            shift = 0 if listing == 5 else listing / 10
            vector = tuple(value + shift for value in QUERY)
            for interval, hours in (("1h", 1), ("4h", 4)):
                common = (
                    listing,
                    "BINANCE",
                    "SPOT",
                    f"ASSET{listing}",
                    interval,
                )
                end = START + timedelta(hours=12 * hours)
                connection.execute(
                    "insert into chart_window_feature_fixed_12 values "
                    "(%s, %s, %s, %s, %s, 12, %s, %s, %s, %s::vector, 0, 0, 100, 100, 100, 1, 0)",
                    (
                        *common,
                        START,
                        end,
                        FEATURE_VERSION,
                        _vector_literal(list(vector)),
                    ),
                )
                connection.execute(
                    "insert into chart_window_price_feature_v2_12 values "
                    "(%s, %s, %s, %s, %s, %s, %s, %s, %s::vector)",
                    (
                        *common,
                        START,
                        end,
                        FEATURE_VERSION,
                        _vector_literal(list(vector[::4])),
                    ),
                )
        # Unmatched nearest rows must not consume the bounded candidate budget.
        connection.execute(
            "insert into chart_window_price_feature_v2_12 "
            "select market_symbol_id, exchange, market_type, symbol, interval_code, "
            "window_start_time - interval '1 day', window_end_time - interval '1 day', "
            "feature_version, price_embedding from chart_window_price_feature_v2_12 "
            "where market_symbol_id = 5"
        )
        connection.execute(
            "insert into chart_window_feature_fixed_12 "
            "select market_symbol_id, exchange, market_type, symbol, interval_code, window_size, "
            "window_start_time + interval '1 day', window_end_time + interval '1 day', "
            "feature_version, embedding, price_change_pct, volatility, avg_quote_volume, "
            "max_quote_volume, total_quote_volume, volume_spike_ratio, volume_trend_slope "
            "from chart_window_feature_fixed_12 where market_symbol_id = 5"
        )
        connection.execute(
            "create index fixture_structure_hnsw on chart_window_feature_fixed_12 "
            "using hnsw (embedding vector_l2_ops)"
        )
        for interval in ("1h", "4h"):
            connection.execute(
                f"create index fixture_price_{interval}_hnsw "
                f"on chart_window_price_feature_v2_12_{interval} "
                "using hnsw (price_embedding vector_l2_ops)"
            )
        yield connection
    finally:
        connection.execute("set search_path to public")
        connection.execute(f"drop schema if exists {schema} cascade")
        connection.close()


@pytest.mark.parametrize("channel", ["price", "structure"])
@pytest.mark.parametrize("exact", [False, True])
@pytest.mark.parametrize(
    ("options", "expected_ids"),
    [
        (SearchOptions(), [5, 1, 2]),
        (SearchOptions(asset_classes=("crypto",)), [1, 2]),
        (SearchOptions(asset_classes=("equity",)), [3, 4]),
        (SearchOptions(instrument_types=("etf",)), [4]),
        (SearchOptions(product_forms=(ProductForm.CASH,)), [1, 3, 4]),
        (SearchOptions(product_forms=(ProductForm.DERIVATIVE,)), [2]),
        (SearchOptions(asset_classes=("unknown",)), [5]),
        (SearchOptions(instrument_types=("unknown",)), [5]),
        (SearchOptions(product_forms=(ProductForm.UNKNOWN,)), [5]),
        (
            SearchOptions(
                asset_classes=("equity",), product_forms=(ProductForm.DERIVATIVE,)
            ),
            [],
        ),
    ],
)
def test_v2_lanes_filter_stored_classifications_before_limit(
    v2_catalog, channel, exact, options, expected_ids
):
    vector = QUERY[::4] if channel == "price" else QUERY
    sql, params = _v2_sidecar_query(
        12, vector, CandleInterval.ONE_HOUR, options, 3, channel=channel, exact=exact
    )

    rows = v2_catalog.execute(sql, params).fetchall()

    assert [row["market_symbol_id"] for row in rows] == expected_ids
    for row in rows:
        assert row["interval_code"] == "1h"
        assert (
            row["asset_class"],
            row["instrument_type"],
            row["product_form"],
        ) == IDENTITIES[row["market_symbol_id"]]


@pytest.mark.parametrize("channel", ["price", "structure"])
def test_v2_ann_can_use_driving_vector_index_across_intervals(v2_catalog, channel):
    vector = QUERY[::4] if channel == "price" else QUERY
    options = SearchOptions(
        candidate_intervals=(CandleInterval.ONE_HOUR, CandleInterval.FOUR_HOURS)
    )
    sql, params = _v2_sidecar_query(
        12, vector, CandleInterval.ONE_HOUR, options, 3, channel=channel
    )

    with v2_catalog.transaction():
        # Tiny fixtures otherwise favor sequential scans irrespective of ANN eligibility.
        v2_catalog.execute("set local enable_seqscan = off")
        plan = v2_catalog.execute("explain (format json) " + sql, params).fetchone()[
            "QUERY PLAN"
        ][0]["Plan"]
        rows = v2_catalog.execute(sql, params).fetchall()

    nodes, pending = [], [plan]
    while pending:
        node = pending.pop()
        nodes.append(node)
        pending.extend(node.get("Plans", []))
    index_names = {node.get("Index Name", "") for node in nodes}
    expected = (
        {"fixture_price_1h_hnsw", "fixture_price_4h_hnsw"}
        if channel == "price"
        else {"fixture_structure_hnsw"}
    )
    assert expected <= index_names
    assert len(rows) == 3
    assert all(row["window_start_time"] == START for row in rows)
