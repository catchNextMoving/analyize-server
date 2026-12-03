"""Mixed-corpus SQL plans, exact equivalence and ANN recall on PostgreSQL/pgvector.

The fixture is synthetic, not a production latency or human relevance benchmark.
"""

import json
import math
import os
import random
import re
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from psycopg.rows import dict_row

from app.candle_features.encoding import build_candle_window_feature
from app.candle_features.models import (
    FEATURE_VERSION,
    SUPPORTED_WINDOW_SIZES,
    WindowFeature,
)
from app.market_data.adapters.catalog_contract import audit_catalog
from app.market_data.models import Candle
from app.shared.enums import CandleInterval, ProductForm
from app.similarity_search.adapters.postgres import PostgresCandidateSearchRepository
from app.similarity_search.adapters.postgres_filters import _vector_literal
from app.similarity_search.adapters.postgres_rows import _row_to_candidate
from app.similarity_search.models import SearchOptions
from app.similarity_search.ranking import RankingService
from app.similarity_search.ranking_models import RankingWeights

pytestmark = pytest.mark.integration
START = datetime(2024, 1, 1, tzinfo=timezone.utc)
CASES = {
    "all": SearchOptions(),
    "crypto": SearchOptions(asset_classes=("crypto",)),
    "equity": SearchOptions(asset_classes=("equity",)),
    "cash": SearchOptions(product_forms=(ProductForm.CASH,)),
    "derivative": SearchOptions(product_forms=(ProductForm.DERIVATIVE,)),
    "stock_cash": SearchOptions(
        asset_classes=("equity",),
        instrument_types=("common_stock",),
        product_forms=(ProductForm.CASH,),
    ),
    "etf": SearchOptions(instrument_types=("etf",)),
    "unknown": SearchOptions(
        asset_classes=("unknown",),
        instrument_types=("unknown",),
        product_forms=(ProductForm.UNKNOWN,),
    ),
    "conflict": SearchOptions(
        asset_classes=("equity",), product_forms=(ProductForm.DERIVATIVE,)
    ),
}


def _identity(index):
    if index <= 60: return "crypto", "spot_pair", "cash"  # fmt: skip # noqa: E701
    if index <= 80: return "crypto", "perpetual_future", "derivative"  # fmt: skip # noqa: E701
    if index <= 90: return "equity", "common_stock", "cash"  # fmt: skip # noqa: E701
    if index <= 95: return "equity", "etf", "cash"  # fmt: skip # noqa: E701
    return "unknown", "unknown", "unknown"


@pytest.fixture(scope="module")
def corpus():
    url = os.getenv("TEST_DB_URL")
    if not url: pytest.skip("set TEST_DB_URL for PostgreSQL/pgvector candidate tests")  # fmt: skip # noqa: E701
    schema = f"candidate_filters_{uuid.uuid4().hex}"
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
            "create table market_symbol (id bigint primary key, listing_id text, display_name text, asset_class text, instrument_type text, product_form text, data_provider text, currency text)"
        )
        with connection.cursor().copy("copy market_symbol from stdin") as copy:
            for index in range(1, 101):
                copy.write_row(
                    (
                        index,
                        f"listing-{index}",
                        f"Asset {index}",
                        *_identity(index),
                        "fixture",
                        "USD",
                    )
                )
        randomizer = random.Random(9158)
        vectors = {}
        rows_per_interval = int(os.getenv("CANDIDATE_TEST_ROWS_PER_INTERVAL", "800"))
        for size in SUPPORTED_WINDOW_SIZES:
            table = f"chart_window_feature_fixed_{size}"
            connection.execute(
                f"create table {table} (market_symbol_id bigint, exchange text, market_type text, symbol text, interval_code text, window_size int, window_start_time timestamptz, window_end_time timestamptz, feature_version text, embedding vector({size * 4}), price_change_pct float8, volatility float8, avg_quote_volume float8, max_quote_volume float8, total_quote_volume float8, volume_spike_ratio float8, volume_trend_slope float8, primary key(market_symbol_id, interval_code, window_start_time, feature_version))"
            )
            fixed_rows = []
            for interval, hours in (("1h", 1), ("4h", 4), ("1d", 24)):
                for index in range(rows_per_interval):
                    listing = index % 100 + 1
                    vector = [randomizer.random() for _ in range(size * 4)]
                    if index == 0: vectors[size, interval] = vector  # fmt: skip # noqa: E701
                    start = START + timedelta(days=200 * (index // 100))
                    end = start + timedelta(hours=size * hours)
                    # Unknown metadata deliberately uses BINANCE/SPOT: no inference is allowed.
                    exchange = "NASDAQ" if 80 < listing <= 95 else "BINANCE"
                    market = "USD_M_FUTURES" if 60 < listing <= 80 else "SPOT"
                    common = (listing, exchange, market, f"ASSET{listing}", interval)
                    fixed_rows.append(
                        (
                            *common,
                            size,
                            start,
                            end,
                            FEATURE_VERSION,
                            _vector_literal(vector),
                            0,
                            0,
                            100,
                            100,
                            100,
                            1,
                            0,
                        )
                    )
            with connection.cursor().copy(f"copy {table} from stdin") as copy:
                for row in fixed_rows: copy.write_row(row)  # fmt: skip # noqa: E701
            connection.execute(
                f"create index on {table} using hnsw (embedding vector_l2_ops)"
            )
            connection.execute(f"analyze {table}")
        connection.execute("analyze market_symbol")
        connection.execute("set hnsw.ef_search = 200")
        connection.execute("set hnsw.iterative_scan = 'strict_order'")
        connection.execute("set hnsw.max_scan_tuples = 20000")
        yield connection, vectors
    finally:
        connection.execute("set search_path to public")
        connection.execute(f"drop schema if exists {schema} cascade")
        connection.close()


class _Capture:
    def __init__(self):
        self.sql = None
        self.params = None

    def run_read(self, operation, **kwargs): return operation(self)  # fmt: skip

    def execute(self, sql, params):
        self.sql = sql
        self.params = params
        return self

    def fetchall(self): return []  # fmt: skip


def _query(size, interval, options, vector, *, exact=False):
    capture = _Capture()
    repository = PostgresCandidateSearchRepository(capture)
    repository.search(
        WindowFeature(size, size * 4, FEATURE_VERSION, vector), interval, options
    )
    sql = capture.sql
    if exact: sql = sql.replace("embedding <-> %s::vector", "(embedding <-> %s::vector) + 0")  # fmt: skip # noqa: E701
    return sql, capture.params


def _legacy(sql):
    document = "catalog_json"
    prefix = ""
    sql = sql.replace(
        "select feature.*,", "select feature.*, to_jsonb(catalog) as catalog_json,"
    )
    fallback = {
        "asset_class": f"case when upper({prefix}exchange) in ('BINANCE', 'BYBIT', 'OKX', 'UPBIT', 'BITHUMB', 'COINBASE') then 'crypto' else 'unknown' end",
        "instrument_type": f"case upper({prefix}market_type) when 'SPOT' then 'spot_pair' when 'USD_M_FUTURES' then 'perpetual_future' when 'COIN_M_FUTURES' then 'futures_contract' else 'unknown' end",
        "product_form": f"case upper({prefix}market_type) when 'SPOT' then 'cash' when 'USD_M_FUTURES' then 'derivative' when 'COIN_M_FUTURES' then 'derivative' else 'unknown' end",
    }
    for column, inferred in fallback.items():
        sql = re.sub(
            rf"(?<![\w.])(?:catalog\.)?{column} in \(",
            f"lower(coalesce({document} ->> '{column}', {inferred})) in (",
            sql,
        )
    return sql


def _keys(rows):
    return {
        (row["market_symbol_id"], row["interval_code"], row["window_start_time"])
        for row in rows
    }


def _nodes(plan):
    yield plan
    for child in plan.get("Plans", []): yield from _nodes(child)  # fmt: skip # noqa: E701


@pytest.mark.parametrize("size", SUPPORTED_WINDOW_SIZES)
@pytest.mark.parametrize(
    "interval",
    [CandleInterval.ONE_HOUR, CandleInterval.FOUR_HOURS, CandleInterval.ONE_DAY],
)
def test_classification_plans_counts_and_recall(corpus, size, interval):
    connection, vectors = corpus
    vector = vectors[size, interval.value]
    for name, case in CASES.items():
        options = replace(case, candidate_intervals=(interval,))
        sql, params = _query(size, interval, options, vector)
        exact_sql, exact_params = _query(size, interval, options, vector, exact=True)
        reference = connection.execute(exact_sql, exact_params).fetchall()
        legacy_reference = connection.execute(
            _legacy(exact_sql), exact_params
        ).fetchall()
        assert _keys(reference) == _keys(legacy_reference)
        rows = connection.execute(sql, params).fetchall()
        assert len(rows) == len(reference), (
            name,
            size,
            len(rows),
            len(reference),
        )
        for row in rows:
            asset, instrument, product = _identity(row["market_symbol_id"])
            assert not options.asset_classes or asset in options.asset_classes
            assert (
                not options.instrument_types or instrument in options.instrument_types
            )
            assert not options.product_forms or product in options.product_forms
            assert (
                row["asset_class"],
                row["instrument_type"],
                row["product_form"],
            ) == (asset, instrument, product)
        recall = (
            len(_keys(rows) & _keys(reference)) / len(reference) if reference else 1.0
        )
        assert recall >= 0.95, (name, size, recall)
        measured = {}
        for label, statement in (("old", _legacy(sql)), ("new", sql)):
            plan = connection.execute(
                "explain (analyze, buffers, format json) " + statement, params
            ).fetchone()["QUERY PLAN"][0]
            measured[label] = {
                "ms": plan["Execution Time"],
                "nodes": sorted({node["Node Type"] for node in _nodes(plan["Plan"])}),
                "indexes": sorted(
                    {
                        node["Index Name"]
                        for node in _nodes(plan["Plan"])
                        if "Index Name" in node
                    }
                ),
                "shared_hit_blocks": plan["Plan"].get("Shared Hit Blocks", 0),
            }
        print(
            json.dumps(
                {
                    "size": size,
                    "interval": interval.value,
                    "filter": name,
                    "count": len(rows),
                    "recall": recall,
                    **measured,
                }
            )
        )


def test_catalog_audit_reports_dirty_values_without_inference(corpus):
    connection, _ = corpus
    assert all(
        not row["missing"] and not row["noncanonical"]
        for row in audit_catalog(connection)
    )
    with connection.transaction(force_rollback=True):
        connection.execute(
            "update market_symbol set asset_class = null, instrument_type = ' Common_Stock ', product_form = ' INVALID ' where id = 100"
        )
        audit = {row["column"]: row for row in audit_catalog(connection)}
        assert audit["asset_class"]["missing"] == 1
        assert audit["instrument_type"]["noncanonical"] == 1
        assert audit["product_form"]["invalid"] == 1


def test_mixed_corpus_final_top_20_matches_brute_force_ranking(corpus):
    connection, _ = corpus

    class Factory:
        def run_read(self, operation, **kwargs): return operation(connection)  # fmt: skip

    with connection.transaction(force_rollback=True):
        connection.execute("truncate chart_window_feature_fixed_12")
        connection.execute(
            "create table kline_candle (market_symbol_id bigint, interval_code text, open_time timestamptz, close_time timestamptz, open_price float8, high_price float8, low_price float8, close_price float8, volume float8, quote_asset_volume float8)"
        )
        all_candidates = []
        candles_by_listing = {}
        repository = PostgresCandidateSearchRepository(Factory())
        for index in range(1, 101):
            candles = []
            for step in range(12):
                close = (
                    100
                    + 10 * math.sin(step / 4 + (index - 1) / 20)
                    + step * index / 100
                )
                candles.append(
                    Candle(
                        START + timedelta(hours=step),
                        START + timedelta(hours=step + 1),
                        close - 0.5,
                        close + 1,
                        close - 1,
                        close,
                        100 + step,
                        10000 + step,
                    )
                )
            candles_by_listing[index] = candles
            feature = build_candle_window_feature(candles, window_size=12)
            asset, instrument, product = _identity(index)
            exchange = "NASDAQ" if 80 < index <= 95 else "BINANCE"
            market = "USD_M_FUTURES" if 60 < index <= 80 else "SPOT"
            common = (index, exchange, market, f"ASSET{index}", "1h")
            connection.execute(
                "insert into chart_window_feature_fixed_12 values (%s,%s,%s,%s,%s,12,%s,%s,%s,%s::vector,0,0,100,100,100,1,0)",
                (
                    *common,
                    START,
                    START + timedelta(hours=12),
                    FEATURE_VERSION,
                    _vector_literal(feature.vector),
                ),
            )
            for candle in candles:
                connection.execute(
                    "insert into kline_candle values (%s,'1h',%s,%s,%s,%s,%s,%s,%s,%s)",
                    (
                        index,
                        candle.open_time,
                        candle.close_time,
                        candle.open,
                        candle.high,
                        candle.low,
                        candle.close,
                        candle.volume,
                        candle.quote_volume,
                    ),
                )
            all_candidates.append(
                _row_to_candidate(
                    {
                        "market_symbol_id": index,
                        "exchange": exchange,
                        "market_type": market,
                        "symbol": f"ASSET{index}",
                        "listing_id": f"listing-{index}",
                        "asset_class": asset,
                        "instrument_type": instrument,
                        "product_form": product,
                        "interval_code": "1h",
                        "window_size": 12,
                        "window_start_time": START,
                        "window_end_time": START + timedelta(hours=12),
                        "vector_distance": 0,
                    },
                    candles,
                )
            )
        query_candles = candles_by_listing[1]
        feature = build_candle_window_feature(query_candles, window_size=12)
        repository = PostgresCandidateSearchRepository(Factory())
        ranker = RankingService()
        for options in CASES.values():
            candidates = repository.search(feature, CandleInterval.ONE_HOUR, options)
            expected = [
                candidate
                for candidate in all_candidates
                if (
                    not options.asset_classes
                    or candidate.listing.asset_class in options.asset_classes
                )
                and (
                    not options.instrument_types
                    or candidate.listing.instrument_type in options.instrument_types
                )
                and (
                    not options.product_forms
                    or candidate.listing.product_form in options.product_forms
                )
            ]
            assert len(candidates) == len(expected)
            actual_ranked = ranker.rerank(
                query_candles, candidates, RankingWeights(), query_feature=feature
            )[:20]
            expected_ranked = ranker.rerank(
                query_candles, expected, RankingWeights(), query_feature=feature
            )[:20]
            assert [
                result.candidate.listing.listing_id for result in actual_ranked
            ] == [result.candidate.listing.listing_id for result in expected_ranked]
            assert [result.score for result in actual_ranked] == pytest.approx(
                [result.score for result in expected_ranked], abs=1e-6
            )
