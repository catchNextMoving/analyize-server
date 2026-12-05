"""Verify cross-block ranks, tie fallback and live changes on a real PostgreSQL snapshot."""

import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from random import Random
from types import SimpleNamespace
from uuid import uuid4

import numpy as np
import psycopg
import pytest
from psycopg import sql
from psycopg.rows import dict_row

from app.adapters.postgres import DeadlineConnection
from app.candle_features.encoding import build_candle_window_feature
from app.market_data.adapters.postgres_candles import PostgresMarketDataRepository
from app.market_data.adapters.postgres_symbols import PostgresMarketSymbolRepository
from app.shared.enums import CandleInterval, QuerySourceType
from app.similarity_search.adapters import postgres_price_history as history
from app.similarity_search.adapters.postgres_projected_windows import (
    verified_price_candidates,
)
from app.similarity_search.adapters.postgres_rows import (
    _iter_completed_candidate_candles,
)
from app.similarity_search.diversity import select_diverse_results
from app.similarity_search.execution import _retrieval_pattern
from app.similarity_search.models import (
    QueryWindowExclusion,
    RankingWeights,
    SearchOptions,
)
from app.similarity_search.ranking_v2 import V2RankingStrategy
from app.similarity_search.scoring_v2 import chart_price_channels

pytestmark = pytest.mark.integration


@pytest.fixture
def snapshot_db():
    url = os.getenv("TEST_DB_URL")
    if not url: pytest.skip("set TEST_DB_URL for PostgreSQL integration")  # fmt: skip # noqa: E701
    auth = dict(
        user=os.getenv("TEST_DB_USERNAME"),
        password=os.getenv("TEST_DB_PASSWORD"),
        row_factory=dict_row,
    )
    schema = sql.Identifier("history_" + uuid4().hex)
    with (
        psycopg.connect(url.removeprefix("jdbc:"), **auth) as reader,
        psycopg.connect(url.removeprefix("jdbc:"), **auth) as writer,
    ):
        writer.execute(sql.SQL("create schema {}").format(schema))
        for conn in (writer,reader): conn.execute(sql.SQL("set search_path to {}").format(schema))  # fmt: skip # noqa: E701
        writer.execute(
            "create table market_symbol(id int, exchange text, symbol text, market_type text, asset_class text, instrument_type text, product_form text, listing_id text, display_name text, data_provider text, currency text)"
        )
        writer.execute(
            "insert into market_symbol values(1,'BINANCE','BTCUSDT','SPOT','crypto','spot_pair','cash','btc-spot','Bitcoin','BINANCE','USDT'),(2,'BINANCE','BTCUSDT','USD_M_FUTURES','crypto','perpetual_future','derivative','btc-perp','Bitcoin','BINANCE','USDT')"
        )
        writer.execute(
            "create table kline_candle(market_symbol_id int, interval_code text, open_time timestamptz, close_time timestamptz, open_price float8,high_price float8,low_price float8,close_price float8,volume float8,quote_asset_volume float8,primary key(market_symbol_id,interval_code,open_time))"
        )
        writer.commit()
        reader.commit()
        try: yield DeadlineConnection(reader,10),writer  # fmt: skip # noqa: E701
        finally:
            reader.rollback()
            writer.rollback()
            writer.execute(sql.SQL("drop schema {} cascade").format(schema))


def test_source_exchange_filters_the_catalog_before_exact_and_base_lookup_limits(
    snapshot_db,
):
    db, writer = snapshot_db
    writer.execute("alter table market_symbol add column base_asset text default 'BTC'")
    writer.execute(
        "insert into market_symbol (id, exchange, symbol, market_type) "
        "select 2 + n, 'VENUE' || n, 'BTCUSDT', 'SPOT' from generate_series(1, 21) as n"
    )
    writer.commit()

    class Factory:
        def run_read(self, read, *, operation_name): return read(db)  # fmt: skip # noqa: E701

    repository = PostgresMarketSymbolRepository(Factory())
    for lookup, term in (
        (repository.find_by_symbol, "BTCUSDT"),
        (repository.find_by_base_asset, "BTC"),
    ):
        matches = lookup(term, exchange="venue21")
        assert [(match.symbol, match.exchange) for match in matches] == [
            ("BTCUSDT", "VENUE21")
        ]
        assert lookup(term, exchange="OKX") == []


def test_historical_source_uses_the_requested_listing_after_trading_stops(snapshot_db):
    db, writer = snapshot_db
    writer.execute("alter table market_symbol add column status text default 'TRADING'")
    writer.execute("update market_symbol set status = 'BREAK' where id = 1")
    start = datetime(2024, 1, 10, tzinfo=UTC)
    end = start + timedelta(days=1)
    for listing_id, price in ((1, 10), (2, 20)):
        writer.execute(
            "insert into kline_candle values (%s, '1d', %s, %s, %s, %s, %s, %s, 100, 1000)",
            (
                listing_id,
                start,
                end - timedelta(milliseconds=1),
                price,
                price,
                price,
                price,
            ),
        )
    writer.commit()

    class Factory:
        settings = SimpleNamespace(database_max_source_candles=100)

        def run_read(self, read, *, operation_name): return read(db)  # fmt: skip # noqa: E701

    repository = PostgresMarketDataRepository(Factory())
    for market, price in (("SPOT", 10), ("USD_M_FUTURES", 20)):
        candles = repository.get_candles(
            "BTCUSDT",
            CandleInterval("1d"),
            start,
            end,
            exchange="BINANCE",
            market_type=market,
        )
        assert [bar.close for bar in candles] == [price]


@pytest.mark.parametrize(
    "source", [QuerySourceType.DB_OHLCV, QuerySourceType.IMAGE_EXTRACTED]
)
def test_dated_query_ranks_all_requested_timeframes_in_one_snapshot(
    snapshot_db, source
):
    db, writer = snapshot_db
    start = datetime(2024, 2, 1, tzinfo=UTC)
    intervals = (CandleInterval.FIVE_MINUTES, CandleInterval.FIFTEEN_MINUTES)
    pattern = [100, 101, 104, 102, 99, 96, 97, 100, 102, 101, 105, 103]
    rows = []
    for interval, minutes in zip(intervals, (5, 15), strict=True):
        step = timedelta(minutes=minutes)
        for i in range(75):
            at = start + i * step
            opening = pattern[i % len(pattern)]
            close = pattern[(i + 1) % len(pattern)]
            rows.append(
                (
                    1,
                    interval.value,
                    at,
                    at + step - timedelta(milliseconds=1),
                    opening,
                    max(opening, close) + 1,
                    min(opening, close) - 1,
                    close,
                    1,
                    100 + i % 12,
                )
            )
    with writer.cursor() as cursor:
        cursor.executemany(
            "insert into kline_candle values(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)", rows
        )
    writer.commit()
    stop = start + timedelta(hours=10)
    reads = [
        dict(
            row,
            window_start_time=start,
            window_end_time=stop,
            interval_code=row["history_interval"],
        )
        for row in history.history_ranges(
            db, SearchOptions(), [iv.value for iv in intervals]
        )
    ]
    series = list(_iter_completed_candidate_candles(db, reads))
    query = series[0][12:24]
    feature = build_candle_window_feature(query)
    weights = RankingWeights(0.82, 0.07, 0.07, 0.02, 0.02)
    if source == QuerySourceType.IMAGE_EXTRACTED: feature = replace(feature, image_price_channels=chart_price_channels(query))  # fmt: skip # noqa: E701
    options = SearchOptions(
        candidate_intervals=intervals,
        start_time_from=start + timedelta(minutes=5),
        end_time_to=stop,
        channel_pattern=_retrieval_pattern(weights, feature, source, lambda: query),
    )
    assert history.supports_history_search(options)
    strategy = V2RankingStrategy()

    def score(candidate): return strategy.score(query, candidate, weights, source, feature)  # fmt: skip

    candidates = []
    for row, bars in zip(reads, series, strict=True):
        for offset in range(len(bars) - 11):
            sample = bars[offset : offset + 12]
            if sample[0].open_time < options.start_time_from or sample[-1].close_time > stop: continue  # fmt: skip # noqa: E701
            candidates.extend(
                verified_price_candidates(
                    [(dict(row, window_size=12), sample)], options, feature
                )
            )
    expected = select_diverse_results([score(c) for c in candidates], options.top_k)
    assert {r.candidate.interval for r in expected} == set(intervals)
    db.raw_connection.commit()
    actual = history.certify_price_history(
        db, feature, intervals[0], options, (0.1, 0.05), score, lambda *_: None
    )
    assert actual == expected


@pytest.mark.parametrize(
    ("mixed_cutoff", "image", "dated_db", "cutoff"),
    [
        (False, False, False, None),
        ("multiple", False, False, None),
        ("single", False, False, None),
        (False, True, False, None),
        (False, False, True, None),
        (False, False, True, "partial"),
        (False, False, True, "canceled"),
    ],
)
def test_all_native_starts_and_concurrent_edits_share_one_snapshot(
    snapshot_db, monkeypatch, mixed_cutoff, image, dated_db, cutoff
):
    db, writer = snapshot_db
    step = timedelta(minutes=5)
    start = datetime(2022, 1, 3, 4, 5, 14, 800000, tzinfo=UTC)
    rng = Random(844)
    prices = [80 + rng.uniform(-7, 7) for _ in range(146)]
    for market in (1, 2):
        rows = []
        for i, price in enumerate(prices):
            if i==43: continue  # fmt: skip # noqa: E701
            at = start + i * step
            rows.append(
                (
                    market,
                    "5m",
                    at,
                    at + step - timedelta(milliseconds=1),
                    price,
                    price + 2,
                    price - 2,
                    price + 0.7,
                    1,
                    None if i == 32 else 45 + i % 9,
                )
            )
        # An extra timestamp between the last required and the next nominal open.
        at = start + 143 * step + timedelta(milliseconds=230)
        rows.append((market, "5m", at, at + step, 80, 82, 78, 81, 1, 55))
        with writer.cursor() as cursor: cursor.executemany("insert into kline_candle values(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",rows)  # fmt: skip # noqa: E701
    writer.commit()
    monkeypatch.setattr(history, "_BLOCK", 45)
    # Two listings of 146 bars with overlapping block tails exceed 23 KiB raw.
    # The same mixed search fits when only timestamp runs can be compressed.
    if dated_db: monkeypatch.setattr(history, "_MAX_BYTES", 23 * 1024)  # fmt: skip # noqa: E701
    iv = CandleInterval.FIVE_MINUTES
    query_type = QuerySourceType.IMAGE_EXTRACTED if image else QuerySourceType.DB_OHLCV
    read_all = dict(
        window_start_time=start,
        window_end_time=start + 147 * step,
        interval_code=iv.value,
    )
    reads = [
        dict(row, **read_all)
        for row in history.history_ranges(db, SearchOptions(), ["5m"])
    ]
    all_bars = list(_iter_completed_candidate_candles(db, reads))
    source = all_bars[0][75:99]
    feature = build_candle_window_feature(source, 24)
    weights = RankingWeights(0.4, 0.2, 0.1, 0.25, 0.05)
    options = SearchOptions(
        channel_pattern=_retrieval_pattern(
            weights, feature, query_type, lambda: source
        ),
        min_avg_quote_volume=41,
        candidate_intervals=(iv, CandleInterval.ONE_HOUR)
        if mixed_cutoff == "multiple"
        else (iv,),
        start_time_from=start if image or dated_db else None,
        end_time_to=start + 146 * step if image or dated_db or mixed_cutoff else None,
        query_window_exclusion=QueryWindowExclusion(
            "BTCUSDT", "BINANCE", "SPOT", iv, source[0].open_time, source[-1].close_time
        ),
    )
    strategy = V2RankingStrategy()

    def score(c): return strategy.score([] if image else source,c,weights,query_type,feature)  # fmt: skip

    candidates = []
    for row, bars in zip(reads, all_bars, strict=True):
        for i in range(len(bars) - 23):
            sample = bars[i : i + 24]
            if all(b.open_time - a.open_time == step for a, b in pairwise(sample)):
                candidates.extend(
                    verified_price_candidates(
                        [(dict(row, window_size=24), sample)], options, feature
                    )
                )
    expected = select_diverse_results([score(c) for c in candidates], options.top_k)
    assert expected and all(
        r.candidate.start_time.microsecond == 800000 for r in expected
    )
    db.raw_connection.commit()

    def mutate_after_snapshot(connection, sizes):
        assert (
            connection.execute("show transaction_isolation").fetchone()[
                "transaction_isolation"
            ]
            == "repeatable read"
        )
        assert tuple(sizes) == (24,)
        writer.execute("delete from kline_candle")
        writer.commit()

    if cutoff:
        real_screen = history._screen_block

        def screen(*args):
            result = real_screen(*args)
            monkeypatch.setattr(
                history, "remaining_timeout_seconds", lambda cap: min(cap, 10)
            )
            return result

        monkeypatch.setattr(history, "_screen_block", screen)
        if cutoff == "canceled":

            def slow_finalists(connection, requests): return connection.execute("select pg_sleep(4)")  # fmt: skip

            monkeypatch.setattr(history, "read_distinct_windows", slow_finalists)

    actual = history.certify_price_history(
        db,
        feature,
        iv,
        options,
        (0.1, 0.05),
        score,
        mutate_after_snapshot,
        indexed_single_interval=mixed_cutoff == "single",
    )
    if cutoff == "partial":
        assert (
            isinstance(actual, history.PartialHistoryCandidates) and actual.candidates
        )
        assert {c.candidate_id for c in actual.candidates} <= {
            c.candidate_id for c in candidates
        }
    elif cutoff == "canceled":
        assert actual is None
        assert db.execute("select 1 as value").fetchone()["value"] == 1
    else: assert actual == expected  # fmt: skip # noqa: E701
    db.raw_connection.commit()
    assert (
        history.certify_price_history(
            db, feature, iv, options, (0.1, 0.05), score, lambda *_: None
        )
        == []
    )


def test_unresolved_rounded_ties_do_not_claim_an_exact_result(snapshot_db, monkeypatch):
    db, writer = snapshot_db
    writer.execute(
        """insert into kline_candle select 1,'5m',t,t+interval '299 seconds',4,5,3,4,1,40 from generate_series('2022-01-01'::timestamptz,'2022-01-02',interval '5 minutes') t"""
    )
    writer.commit()
    row = dict(
        market_symbol_id=1,
        interval_code="5m",
        window_start_time=datetime(2022, 1, 1, tzinfo=UTC),
        window_end_time=datetime(2022, 1, 2, tzinfo=UTC),
    )
    bars = next(_iter_completed_candidate_candles(db, [row]))[:24]
    db.raw_connection.commit()
    weights = RankingWeights(1, 0, 0, 0, 0)
    feature = build_candle_window_feature(bars, 24)
    qtype = QuerySourceType.DB_OHLCV
    options = SearchOptions(
        channel_pattern=_retrieval_pattern(weights, feature, qtype, lambda: bars)
    )
    monkeypatch.setattr(history, "_MAX_STARTS", 8)

    def score(c): return V2RankingStrategy().score(bars,c,weights,qtype,feature)  # fmt: skip

    assert (
        history.certify_price_history(
            db,
            feature,
            CandleInterval.FIVE_MINUTES,
            options,
            (0.1, 0.05),
            score,
            lambda *_: None,
        )
        is None
    )


@pytest.mark.parametrize("fractional", [False, True])
@pytest.mark.parametrize("layout", ["regular", "gap", "off_grid"])
@pytest.mark.parametrize("numeric_prices", [False, True])
def test_compact_blocks_reconstruct_every_binary64_and_native_timestamp(
    snapshot_db, fractional, layout, numeric_prices
):
    db, writer = snapshot_db
    start = datetime(2022, 2, 1, 12, 0, 14, 800001, tzinfo=UTC)
    step = timedelta(minutes=5)
    sql = "insert into kline_candle values(1,'5m',%s,%s,%s,%s,%s,%s,1,%s)"
    for i in range(100):
        if layout=="gap" and i==46: continue  # fmt: skip # noqa: E701
        t = start + i * step
        if layout=="off_grid" and i==54: t+=timedelta(microseconds=17)  # fmt: skip # noqa: E701
        x = (888000 + i) / 100
        if fractional and i==29: x=np.nextafter(x,np.inf).item()  # fmt: skip # noqa: E701
        writer.execute(
            sql,
            (
                t,
                t
                + step
                - timedelta(microseconds=333 if layout == "gap" and i == 81 else 1000),
                x,
                x + 2,
                x - 2,
                x,
                None if i == 31 else 0.125,
            ),
        )
    if numeric_prices:
        changes = ", ".join(
            f"alter column {field} type numeric(38,18) using {field}::text::numeric"
            for field in history.PRICE_FIELDS
        )
        writer.execute(f"alter table kline_candle {changes}")
    writer.commit()
    row = dict(market_symbol_id=1, interval_code="5m", first_open=start)
    options = SearchOptions(min_avg_quote_volume=1)
    versions = []
    costs = []
    for compact, ticks, dense in (
        (False, False, False),
        (True, False, False),
        (True, True, False),
        (True, False, True),
        (True, True, True),
    ):
        blocks = history.HistoryBlocks(options)
        blocks.compact, blocks.ticks, blocks.prefer_dense = compact, ticks, dense
        records = blocks.read(db, row, start, start + 101 * step, 101)
        versions.append(records.tobytes())
        costs.append(blocks.bytes_read)
        assert len(blocks.read(db, row, start - step, start, 3)) == 0
    assert len(set(versions)) == 1
    assert costs[3] == costs[1] + (0 if layout == "regular" else 20)
    assert costs[4] == costs[2] + (0 if layout == "regular" and not fractional else 20)
    if fractional: assert costs[2]==costs[1]  # fmt: skip # noqa: E701
    else: assert costs[2]<costs[1]<costs[0]  # fmt: skip # noqa: E701


@pytest.mark.parametrize("end_dated", [False, True])
def test_native_bar_generation_crosses_chunks_and_republishes_deletions(
    snapshot_db, tmp_path, monkeypatch, end_dated
):
    from contextlib import closing
    from threading import BoundedSemaphore

    from app.shared.external_io import RepositoryInvalidResponse
    from app.similarity_search.adapters import native_bar_index as index
    from app.similarity_search.adapters.postgres_window_index import (
        finish_native_nominations,
        start_native_nominations,
    )
    from scripts import build_bar_index as builder

    db, writer = snapshot_db
    start = datetime(2021, 1, 1, 3, 4, 14, 811232, tzinfo=UTC)
    step = timedelta(minutes=5)
    iv = CandleInterval.FIVE_MINUTES
    targets = [(24, (iv,) if end_dated else (iv, CandleInterval.ONE_HOUR))]
    for i in range(78):
        if i==26: continue  # fmt: skip # noqa: E701
        t = start + i * step
        price = 30 + (i * 17) % 23
        writer.execute(
            "insert into kline_candle values(1,'5m',%s,%s,%s,%s,%s,%s,1,%s)",
            (
                t,
                t + step - timedelta(milliseconds=1),
                price,
                price + 2,
                price - 1,
                price + 0.5,
                None if i == 41 else 50,
            ),
        )
    writer.commit()
    monkeypatch.setattr(builder, "BLOCK_SIZE", 13)
    monkeypatch.setattr(index, "_ADMISSION", BoundedSemaphore(1))
    assert builder.publish(db, tmp_path)[0] == 77
    db.raw_connection.commit()
    row = dict(
        market_symbol_id=1,
        interval_code="5m",
        window_start_time=start + 45 * step,
        window_end_time=start + 69 * step,
    )
    source = next(_iter_completed_candidate_candles(db, [row]))
    feature = build_candle_window_feature(source, 24)
    options = SearchOptions(
        min_avg_quote_volume=40,
        end_time_to=start + 74 * step if end_dated else None,
        candidate_intervals=targets[0][1],
        channel_pattern=_retrieval_pattern(
            RankingWeights(0.15, 0.15, 0.1, 0.5, 0.1),
            feature,
            QuerySourceType.DB_OHLCV,
            lambda: source,
        ),
    )

    def nominees():
        pending = start_native_nominations(db, tmp_path, feature, targets, options)
        assert pending is not None
        try:
            assert (
                start_native_nominations(db, tmp_path, feature, targets, options)
                is None
            )
            return {r["window_start_time"] for r in pending.proposals()}
        finally: pending.close()  # fmt: skip # noqa: E701

    expected = {
        start + i * step
        for i in range(51 if end_dated else 55)
        if not any(i <= j < i + 24 for j in (26, 41))
    }
    assert nominees() == expected
    with closing(index._reader(tmp_path / index.BAR_INDEX)) as prior:
        (token,) = prior.execute("select generation from manifest").fetchone()
        writer.execute(
            "delete from kline_candle where open_time=%s", (start + 60 * step,)
        )
        writer.commit()
        db.raw_connection.commit()
        surviving = {t for t in expected if not t <= start + 60 * step < t + 24 * step}
        pending = start_native_nominations(db, tmp_path, feature, targets, options)
        verified = finish_native_nominations(
            db, pending, feature, options, (0.10, 0.05)
        )
        assert {c.start_time for c in verified} == surviving
        db.raw_connection.commit()
        assert builder.publish(db, tmp_path)[0] == 76
        db.raw_connection.commit()
        assert prior.execute("select generation from manifest").fetchone() == (token,)
        assert nominees() == surviving

    writer.execute("update kline_candle set low_price=-1 where open_time=%s", (start,))
    writer.commit()
    db.raw_connection.commit()
    with pytest.raises(RepositoryInvalidResponse): builder.publish(db,tmp_path)  # fmt: skip # noqa: E701
    db.raw_connection.commit()
    assert nominees() == surviving


def test_projected_finalists_keep_the_scored_candles_after_an_edit(
    snapshot_db, monkeypatch
):
    from app.similarity_search.adapters import postgres_index_projection as projection

    db, writer = snapshot_db
    start = datetime(2023, 1, 1, 12, 0, 14, 123456, tzinfo=UTC)
    step = timedelta(minutes=5)
    for i in range(35):
        t = start + i * step
        writer.execute(
            "insert into kline_candle values(1,'5m',%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                t,
                t + step - timedelta(microseconds=17),
                20 + i,
                22 + i,
                19 + i,
                21 + i,
                None if i == 10 else i,
                None if i == 11 else 50 + i,
            ),
        )
    writer.commit()
    db.execute("set time zone 'Asia/Seoul'")
    iv = CandleInterval.FIVE_MINUTES
    listing = history.history_ranges(db, SearchOptions(), ["5m"])[0]
    request = dict(
        listing,
        interval_code=iv.value,
        window_size=24,
        window_start_time=start + 4 * step,
        window_end_time=start + 28 * step,
    )
    source = next(_iter_completed_candidate_candles(db, [request]))
    feature = build_candle_window_feature(source, 24)
    weights = RankingWeights(0.4, 0.3, 0.2, 0, 0.1)
    options = SearchOptions(
        channel_pattern=_retrieval_pattern(
            weights, feature, QuerySourceType.DB_OHLCV, lambda: source
        )
    )
    bounded = replace(
        options,
        start_time_from=start + 4 * step,
        end_time_to=source[-1].close_time + 2 * step,
    )
    neighbors = projection.projected_index_candidates(
        db, [request], feature, bounded, (0.10, 0.05), radius=2, reserve_seconds=15
    )
    assert {c.start_time for c in neighbors} == {start + i * step for i in (4, 5, 6)}
    with monkeypatch.context() as exhausted:
        exhausted.setattr(projection, "remaining_timeout_seconds", lambda _: 14.9)
        assert not projection.projected_index_candidates(
            db, [request], feature, bounded, (0.10, 0.05), radius=2, reserve_seconds=15
        )
    real = projection.weighted_projection_scores

    def edit(*args, **kwargs):
        writer.execute("delete from kline_candle")
        writer.commit()
        return real(*args, **kwargs)

    monkeypatch.setattr(projection, "weighted_projection_scores", edit)
    result = projection.projected_index_candidates(
        db, [request], feature, options, (0.10, 0.05)
    )
    assert {c.start_time for c in result} == {start + i * step for i in (3, 4, 5)}
    match = next(c for c in result if c.start_time == source[0].open_time)
    assert match.candles == tuple(source)
    assert match.start_time.isoformat() == source[0].open_time.isoformat()
    assert match.end_time.microsecond == source[-1].close_time.microsecond
    assert (
        projection.projected_index_candidates(
            db, [request], feature, options, (0.10, 0.05)
        )
        == []
    )
