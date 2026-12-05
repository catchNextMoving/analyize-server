"""Exercise publication, stale nominations and live raw verification against PostgreSQL."""

import os
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import numpy as np
import psycopg
import pytest
from psycopg.rows import dict_row

from app.adapters.postgres import DeadlineConnection
from app.candle_features.encoding import build_candle_window_feature
from app.core.deadline import SearchDeadlineExceeded
from app.market_data.listings import candidate_listing_from_market
from app.market_data.models import Candle
from app.shared.enums import CandleInterval, QuerySourceType
from app.similarity_search.adapters import postgres_window_index as reader
from app.similarity_search.adapters.postgres_compact_history import read_compact_history
from app.similarity_search.adapters.postgres_related_windows import counterpart_windows
from app.similarity_search.adapters.window_index_features import WINDOW_TYPE
from app.similarity_search.adapters.window_index_pages import PAGE_BOUNDS, PAGE_RECORD
from app.similarity_search.execution import _retrieval_pattern
from app.similarity_search.models import QueryWindowExclusion, SearchOptions
from app.similarity_search.ranking_models import RankingWeights
from scripts import build_window_index as builder

pytestmark = pytest.mark.integration


def test_compact_history_preserves_exact_values_gaps_and_cutoff_within_wire_budget():
    url = os.getenv("TEST_DB_URL")
    if not url: pytest.skip("set TEST_DB_URL for PostgreSQL integration")  # fmt: skip # noqa: E701
    start = datetime(2022, 5, 1, tzinfo=UTC)
    step = timedelta(hours=4)
    cutoff = start + 51 * step - timedelta(milliseconds=1)
    fields = (
        "open_price",
        "high_price",
        "low_price",
        "close_price",
        "quote_asset_volume",
    )
    with psycopg.connect(
        url.removeprefix("jdbc:"),
        user=os.getenv("TEST_DB_USERNAME"),
        password=os.getenv("TEST_DB_PASSWORD"),
        row_factory=dict_row,
    ) as conn:
        conn.execute(
            "create temp table kline_candle(market_symbol_id int, interval_code text, open_time timestamptz, close_time timestamptz, open_price float8, high_price float8, low_price float8, close_price float8, quote_asset_volume float8)"
        )
        conn.execute(
            """insert into kline_candle select 1, '4h', t, case when i=49 then %s::timestamptz + interval '1 microsecond' else t + interval '4 hours' - interval '1 millisecond' end,
                     i+1.00000000000001, i+2, i+1, i+1.5, case when i<>77 then i+3 end from (
                     select i, %s::timestamptz + i*interval '4 hours' + case when i=74 then interval '7 microseconds' else interval '0' end t
                     from generate_series(0,99) g(i) where i not in (5,6,41)) x""",
            (cutoff, start),
        )

        def block(lo,hi): return dict(first_open=start+lo*step,last_open=start+hi*step)  # fmt: skip

        sparse = dict(
            market_symbol_id=1,
            interval_code="4h",
            **block(0, 99),
            index_cutoffs={24: reader._micros(cutoff)},
            native_sizes=[24],
            sampled_blocks=[block(0, 3)],
        )
        dense = dict(
            sparse,
            sampled_blocks=[block(0, 18), block(23, 43), block(48, 69), block(77, 99)],
        )
        empty = dict(dense, market_symbol_id=2)
        projections = list(
            read_compact_history(conn, [sparse, dense, empty], fields, None)
        )
        assert projections[0] is None
        stamps, values, unpublished = projections[1]
        expected = conn.execute(
            "select * from kline_candle order by open_time"
        ).fetchall()
        np.testing.assert_array_equal(
            stamps, [reader._micros(r["open_time"]) for r in expected]
        )
        np.testing.assert_array_equal(
            unpublished, [r["close_time"] > cutoff for r in expected]
        )
        for col in fields:
            np.testing.assert_equal(
                values[col],
                [r[col] if r[col] is not None else np.nan for r in expected],
            )
        assert all(len(col) == 0 for col in projections[2])


def test_publication_uses_complete_snapshots_and_fresh_filtered_candles(
    tmp_path, monkeypatch
):
    url = os.getenv("TEST_DB_URL")
    if not url: pytest.skip("set TEST_DB_URL for PostgreSQL integration")  # fmt: skip # noqa: E701
    start = datetime(2024, 1, 1, tzinfo=UTC)
    step = timedelta(hours=1)
    size = 12
    iv = CandleInterval.ONE_HOUR
    with psycopg.connect(
        url.removeprefix("jdbc:"),
        user=os.getenv("TEST_DB_USERNAME"),
        password=os.getenv("TEST_DB_PASSWORD"),
        row_factory=dict_row,
    ) as raw:
        conn = DeadlineConnection(raw, 20)
        raw.execute(
            "create temp table market_symbol(id int, exchange text, symbol text, market_type text, asset_class text, instrument_type text, product_form text, listing_id text, display_name text, data_provider text, currency text)"
        )
        raw.execute(
            "insert into market_symbol values(1,'BINANCE','BTCUSDT','SPOT','crypto','spot_pair','cash','btc-spot','Bitcoin','BINANCE','USDT')"
        )
        raw.execute(
            "create temp table kline_candle(market_symbol_id int, interval_code text,open_time timestamptz,close_time timestamptz,open_price float8,high_price float8,low_price float8,close_price float8, volume float8,quote_asset_volume float8)"
        )
        src = []
        for i in range(30):
            bar = Candle(
                start + i * step,
                start + (i + 1) * step - timedelta(milliseconds=1),
                50 + i,
                55 + i,
                45 + i,
                50 + i + (i % 3),
                1,
                100,
            )
            src.append(bar)
            raw.execute(
                "insert into kline_candle values (1,'1h',%s,%s,%s,%s,%s,%s,%s,%s)",
                (
                    bar.open_time,
                    bar.close_time,
                    bar.open,
                    bar.high,
                    bar.low,
                    bar.close,
                    bar.volume,
                    bar.quote_volume,
                ),
            )
        raw.commit()
        feature = build_candle_window_feature(src[:size], size)
        weights = RankingWeights(0.8, 0.1, 0.1, 0, 0)
        pattern = _retrieval_pattern(
            weights, feature, QuerySourceType.DB_OHLCV, lambda: src[:size]
        )
        options = SearchOptions(min_avg_quote_volume=100, channel_pattern=pattern)

        def search(): return reader.window_index_candidates(conn, tmp_path, feature, ((size, (iv,)),), options)  # fmt: skip

        def rebuild():
            raw.commit()
            result = builder.rebuild(conn, tmp_path, iv, size)
            raw.commit()
            return result[0]

        monkeypatch.setattr(builder, "_BATCH", 8)
        assert search() == [] and rebuild() == 19
        price = _retrieval_pattern(
            RankingWeights(1, 0, 0, 0, 0),
            feature,
            QuerySourceType.DB_OHLCV,
            lambda: src[:size],
        )
        broad = replace(
            options,
            candidate_intervals=(iv, CandleInterval.ONE_DAY),
            channel_pattern=price,
        )
        native = reader.window_index_candidates(
            conn,
            tmp_path,
            feature,
            ((size, broad.candidate_intervals),),
            broad,
            alignment=(0.1, 0.05),
        )
        assert {c.start_time for c in native} == {b.open_time for b in src[: -size + 1]}
        raw.commit()
        multi = tmp_path / "multi"
        cutoff = src[25].close_time
        totals, published_at = builder.rebuild_sizes(
            conn, multi, iv, [24, 12, 24], cutoff
        )
        raw.commit()
        assert totals == {12: 15, 24: 3} and published_at == cutoff
        for length, expected in totals.items():
            assert builder._current_format(multi, iv, length, cutoff)
            assert not builder._current_format(multi, iv, length, src[24].close_time)
            with closing(sqlite3.connect(multi / f"1h-{length}.sqlite3")) as published:
                starts = [
                    int(t)
                    for (payload,) in published.execute("select payload from pages")
                    for t in np.frombuffer(payload, dtype=PAGE_RECORD)["start"]
                ]
            assert sorted(starts) == [
                int(b.open_time.timestamp()) * 1_000_000 for b in src[:expected]
            ]
        # The 24-bar index stops at candle 25. A request extending past it
        # still includes each of the four new windows across the boundary.
        options_24 = replace(options, end_time_to=src[-1].close_time)
        q24 = build_candle_window_feature(src[:24], 24)
        options_24 = replace(
            options_24,
            channel_pattern=_retrieval_pattern(
                weights, q24, QuerySourceType.DB_OHLCV, lambda: src[:24]
            ),
        )
        extended = reader.window_index_candidates(
            conn, multi, q24, ((24, (iv,)),), options_24
        )
        assert sorted(c.start_time for c in extended) == [b.open_time for b in src[:7]]
        closed = reader.window_index_candidates(
            conn, multi, q24, ((24, (iv,)),), replace(options_24, end_time_to=cutoff)
        )
        assert sorted(c.start_time for c in closed) == [b.open_time for b in src[:3]]
        raw.commit()
        with monkeypatch.context() as unchanged:

            def unexpected_encode(*args): raise AssertionError("an unchanged complete source batch was re-encoded")  # fmt: skip

            unchanged.setattr(builder, "encode_windows", unexpected_encode)
            assert builder.rebuild_sizes(conn, multi, iv, [12, 24], cutoff) == (
                totals,
                cutoff,
            )
        raw.commit()
        detail_usage = set()
        score_errors = reader.WindowIndexQuery.errors

        def record_detail(query, data, cutoff, detail):
            detail_usage.add(detail is not None)
            return score_errors(query, data, cutoff, detail)

        monkeypatch.setattr(reader.WindowIndexQuery, "errors", record_detail)
        leader = search()[0]
        assert detail_usage == {False}
        raw.execute(
            "insert into market_symbol values(2,'BINANCE','BTCUSDT','USD_M_FUTURES','crypto','perpetual_future','derivative','btc-perp','Bitcoin perp','BINANCE','USDT')"
        )
        raw.execute(
            "insert into kline_candle select 2, interval_code,open_time,close_time,open_price,high_price,low_price,close_price,volume,quote_asset_volume from kline_candle where market_symbol_id=1"
        )
        shifted = next(c for c in search() if c.start_time == src[1].open_time)
        dated = replace(
            options,
            start_time_from=start,
            end_time_to=src[size + 1].close_time,
            candidate_intervals=(iv,),
            market_types=("SPOT",),
        )

        def nearby(options, candidate=shifted):
            return [
                c.start_time
                for c in counterpart_windows(conn, [candidate], feature, options)
            ]

        assert nearby(dated) == [start, src[2].open_time]
        assert nearby(
            replace(dated, end_time_to=dated.end_time_to - timedelta(microseconds=1))
        ) == [start]
        assert nearby(replace(dated, start_time_from=src[1].open_time)) == [
            src[2].open_time
        ]
        exclusion = QueryWindowExclusion(
            "BTCUSDT", "BINANCE", "USD_M_FUTURES", iv, start, src[1].open_time
        )
        assert nearby(replace(dated, query_window_exclusion=exclusion)) == [
            src[2].open_time
        ]
        assert nearby(replace(dated, min_avg_quote_volume=101)) == []
        assert nearby(replace(dated, exclude_symbols=("BTCUSDT",))) == []
        assert nearby(replace(dated, end_time_to=None)) == []
        assert (
            nearby(
                replace(dated, channel_pattern=replace(pattern, measured_image=True))
            )
            == []
        )
        assert (
            nearby(
                dated,
                replace(
                    shifted, listing=replace(shifted.listing, listing_id="stale-id")
                ),
            )
            == []
        )
        with raw.transaction(force_rollback=True):
            raw.execute("update market_symbol set listing_id=null where id=1")
            fallback = candidate_listing_from_market(
                symbol="BTCUSDT", exchange="BINANCE", market_type="SPOT"
            )
            assert nearby(dated, replace(shifted, listing=fallback)) == [
                start,
                src[2].open_time,
            ]
            raw.execute(
                "delete from kline_candle where market_symbol_id=1 and open_time=%s",
                (src[2].open_time,),
            )
            assert nearby(dated, replace(shifted, listing=fallback)) == []
        (counterpart,) = counterpart_windows(conn, [leader], feature, options)
        assert counterpart.market_type == "USD_M_FUTURES" and (
            counterpart.start_time,
            counterpart.end_time,
        ) == (leader.start_time, leader.end_time)
        assert not counterpart_windows(
            conn, [leader], feature, replace(options, market_types=("SPOT",))
        )
        assert not counterpart_windows(
            conn, [leader], feature, replace(options, min_total_quote_volume=99999)
        )
        for market_id, symbol in ((3, "ETHUSDT"), (4, "SOLUSDT")):
            raw.execute(
                "insert into market_symbol select %s, exchange, %s, market_type, asset_class, instrument_type, product_form, %s, %s, data_provider, currency from market_symbol where id=1",
                (market_id, symbol, symbol, symbol),
            )
            raw.execute(
                "insert into kline_candle select %s, interval_code,open_time,close_time,open_price,high_price,low_price,close_price,volume,quote_asset_volume from kline_candle where market_symbol_id=1",
                (market_id,),
            )
        eth = replace(
            leader,
            listing=replace(leader.listing, listing_id="ETHUSDT", symbol="ETHUSDT"),
        )
        same_time = [leader, eth]
        spot = replace(options, market_types=("SPOT",))
        (sol,) = counterpart_windows(conn, same_time, feature, spot)
        assert sol.symbol == "SOLUSDT" and sol.start_time == leader.start_time
        assert counterpart_windows(conn, [leader, counterpart], feature, spot) == []
        assert (
            counterpart_windows(
                conn, same_time, feature, replace(spot, exclude_symbols=("SOLUSDT",))
            )
            == []
        )
        with monkeypatch.context() as bounded:
            bounded.setattr(
                "app.similarity_search.adapters.postgres_related_windows._MAX_CONTEMPORARY_BARS",
                2 * size,
            )
            assert counterpart_windows(conn, same_time, feature, spot) == []
        # One ETH minute result is sufficient to compare the same native event
        # on BTC. The SOL listing is outside the supported minute universe.
        minute = CandleInterval.FIVE_MINUTES
        minute_step = timedelta(minutes=5)
        minute_leader = replace(
            eth,
            interval=minute,
            candles=tuple(
                replace(
                    c,
                    open_time=eth.start_time + i * minute_step,
                    close_time=eth.start_time
                    + (i + 1) * minute_step
                    - timedelta(milliseconds=1),
                )
                for i, c in enumerate(eth.candles)
            ),
            end_time=eth.start_time + size * minute_step - timedelta(milliseconds=1),
        )
        raw.execute(
            """insert into kline_candle select id, '5m', t, t + interval '5 minutes' - interval '1 millisecond',
                      10, 12, 9, 11, 100, 1000 from market_symbol cross join lateral
                      generate_series(%s::timestamptz, %s::timestamptz, interval '5 minutes') t""",
            (eth.start_time, eth.start_time + (size - 1) * minute_step),
        )
        assert {
            c.symbol for c in counterpart_windows(conn, [minute_leader], feature, spot)
        } == {"BTCUSDT"}
        assert not counterpart_windows(
            conn, [minute_leader], feature, replace(spot, exclude_symbols=("BTCUSDT",))
        )
        raw.execute("delete from kline_candle where market_symbol_id >= 2")
        raw.execute("delete from market_symbol where id >= 2")
        raw.commit()
        assert {c.start_time for c in search()} == {
            b.open_time for b in src[: -size + 1]
        }
        # A stale nomination must still pass raw continuity and liquidity checks.
        raw.execute("delete from kline_candle where open_time=%s", (src[11].open_time,))
        raw.execute(
            "update kline_candle set quote_asset_volume=0 where open_time=%s",
            (src[13].open_time,),
        )
        raw.commit()
        wanted = {b.open_time for b in src[14:19]}
        assert {c.start_time for c in search()} == wanted
        path = tmp_path / "1h-12.sqlite3"
        with closing(sqlite3.connect(path)) as previous:
            previous.execute("begin")
            assert previous.execute("select sum(count) from chunks").fetchone()[0] == 19
            assert rebuild() == 7
            assert previous.execute("select sum(count) from chunks").fetchone()[0] == 19
        options = replace(
            options,
            channel_pattern=_retrieval_pattern(
                RankingWeights(0.2, 0.5, 0.2, 0.1, 0),
                feature,
                QuerySourceType.DB_OHLCV,
                lambda: src[:size],
            ),
        )
        assert {c.start_time for c in search()} == wanted
        assert detail_usage == {False, True}
        # Recreate the exact earlier layouts, including chronological row order.
        with closing(sqlite3.connect(path)) as legacy:
            legacy.execute("alter table details add column offsets blob")
            for market_id, first, payload in legacy.execute(
                "select id,first,payload from chunks"
            ).fetchall():
                pages = np.frombuffer(payload, dtype=PAGE_BOUNDS)["page"]
                chunks = [
                    np.frombuffer(
                        legacy.execute(
                            "select payload from pages where id=?", (int(i),)
                        ).fetchone()[0],
                        dtype=PAGE_RECORD,
                    )
                    for i in pages
                ]
                ordered = np.sort(np.concatenate(chunks), order="start")
                original = np.empty(len(ordered), dtype=WINDOW_TYPE)
                for name in WINDOW_TYPE.names: original[name] = ordered[name]  # fmt: skip # noqa: E701
                legacy.execute(
                    "update chunks set payload=? where id=? and first=?",
                    (original.tobytes(), market_id, first),
                )
                legacy.execute(
                    "update details set offsets=? where id=? and first=?",
                    (ordered["offset"].tobytes(), market_id, first),
                )
            legacy.execute("drop table pages")
            legacy.execute("update manifest set version=2")
            legacy.commit()
        assert {c.start_time for c in search()} == wanted
        with closing(sqlite3.connect(path)) as legacy:
            legacy.execute("update manifest set version=1")
            legacy.execute("drop table details")
            legacy.commit()
        assert {c.start_time for c in search()} == wanted
        raw.execute(
            "update kline_candle set high_price=-1 where open_time=%s",
            (src[25].open_time,),
        )
        raw.commit()
        with pytest.raises(ValueError,match="invalid candle"): rebuild()  # fmt: skip # noqa: E701
        raw.rollback()
        with closing(sqlite3.connect(path)) as published:
            assert published.execute("select sum(count) from chunks").fetchone()[0] == 7

        def deadline(_): raise SearchDeadlineExceeded()  # fmt: skip

        monkeypatch.setattr(reader, "remaining_timeout_seconds", deadline)
        with pytest.raises(SearchDeadlineExceeded): search()  # fmt: skip # noqa: E701
        with closing(sqlite3.connect(path)) as published:
            published.execute("update manifest set version=-1")
            published.commit()
        assert search() == []
