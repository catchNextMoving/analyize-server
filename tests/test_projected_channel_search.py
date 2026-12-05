from dataclasses import replace
from datetime import timedelta
from math import inf, nextafter
from statistics import mean
from struct import pack

import numpy as np
import pytest

from app.candle_features.encoding import build_candle_window_feature
from app.shared.enums import CandleInterval, QuerySourceType
from app.similarity_search.adapters import postgres_channel_windows as channels
from app.similarity_search.adapters import postgres_projected_windows as projected
from app.similarity_search.adapters import postgres_related_windows as related
from app.similarity_search.adapters.memory_candidates import build_fixture_candidate
from app.similarity_search.adapters.postgres_v2 import _market_price_ranges
from app.similarity_search.adapters.sliding_distances import aligned_rms_by_start
from app.similarity_search.candidate_policy import passes_window_volume_filters
from app.similarity_search.execution import _retrieval_pattern, _single_channel_pattern
from app.similarity_search.models import QueryWindowExclusion, SearchOptions
from app.similarity_search.ranking_models import RankingWeights
from app.similarity_search.scoring_v2 import chart_price_distance


@pytest.mark.parametrize("mode", ["wick", "volume_pattern"])
def test_projected_distances_match_native_filtering_with_gaps_and_nulls(mode):
    seed = build_fixture_candidate(
        "project", "ETHUSDT", CandleInterval.ONE_DAY, 72, 0.4, 0.6
    )
    bars = list(seed.candles)
    bars[13] = replace(bars[13], quote_volume=None)
    del bars[44]
    src = list(seed.candles[14:38])
    q = build_candle_window_feature(src, 24)
    pattern = _single_channel_pattern(
        RankingWeights(0, 0, float(mode == "wick"), float(mode == "volume_pattern"), 0),
        q,
        QuerySourceType.DB_OHLCV,
        lambda: src,
    )
    step = timedelta(days=1)
    micros = [
        (bar.open_time - projected._EPOCH) // projected._MICROSECOND for bar in bars
    ]
    payload = bytearray()
    for stamp, bar in zip(micros, bars, strict=True):
        values = (
            (bar.quote_volume if bar.quote_volume is not None else float("nan"),)
            if mode == "volume_pattern"
            else (bar.open, bar.high, bar.low, bar.close)
        )
        wire_stamp = stamp - projected._PG_EPOCH_MICROS
        payload.extend(pack(">q" + "d" * len(values), wire_stamp, *values))

    class Connection:
        def execute(self, sql, params):
            assert "close_time < current_timestamp" in sql
            assert "close_time <= %s" in sql
            return self

        def fetchall(self):
            return [{"payload": payload}]

    row = dict(
        market_symbol_id=1,
        interval_code="1d",
        first_open=bars[0].open_time,
        last_open=bars[-1].open_time,
    )
    [(stamps, columns, quotes, _)] = projected._read_projections(
        Connection(), [row], mode == "volume_pattern", bars[-1].close_time
    )
    assert list(stamps) == micros
    for size in (12, 24, 48):
        gaps = np.r_[0, np.cumsum(np.diff(stamps) != step // projected._MICROSECOND)]
        valid = gaps[size - 1 :] == gaps[: len(stamps) - size + 1]
        dense = projected._projected_scores(
            columns, pattern, size, valid, quotes=quotes
        )
        canonical = dict(
            channels._window_scores(
                bars,
                channels._channel_columns(bars, pattern),
                size,
                step,
                tuple(channels.prepare_channel_rms(q, size) for q in pattern.columns),
                pattern.turnover_cdf,
            )
        )
        assert set(np.flatnonzero(np.isfinite(dense))) == set(canonical)
        for index,score in canonical.items(): assert dense[index]==pytest.approx(score,abs=1e-12)  # fmt: skip # noqa: E701


@pytest.mark.parametrize(
    ("query_size", "native_size"), [(24, 24), (96, 72), (96, 120), (144, 120)]
)
def test_wick_dot_products_preserve_cutoff_precision_on_flat_and_near_equal_series(
    query_size, native_size
):
    rng = np.random.default_rng(639517)
    for amplitude in (0.0, 1e-12, 0.8):
        series = 0.1 + amplitude * rng.uniform(size=600)
        query = series[:query_size]
        expected = np.asarray(
            projected.resample_series(list(query), max(query_size, native_size))
        )
        distances = aligned_rms_by_start(series, expected, native_size)
        measure = channels.prepare_channel_rms(list(query), native_size)
        reference = [
            measure(series[i : i + native_size]) for i in range(len(distances))
        ]
        assert np.max(np.abs(distances - reference)) < 1e-7


@pytest.mark.parametrize(
    "values", [[0.0] * 30, [None] + [1.2] * 29, [1e18] + [0.1] * 29, [5e-324] * 30]
)
def test_volume_projection_keeps_all_eligible_threshold_boundaries(values):
    # Exact scalar filtering makes the final decision at an ambiguous boundary.
    size = 24
    quotes = np.asarray(values, dtype=float)
    finite = [x for x in values[:size] if x is not None]
    peak = max(finite)
    avg = mean(finite)
    for field, value in (
        ("min_avg_quote_volume", avg),
        ("min_max_quote_volume", peak),
        ("min_total_quote_volume", sum(finite)),
        ("min_volume_spike_ratio", peak / avg if avg else 0.0),
    ):
        for threshold in (
            value,
            nextafter(value, inf),
            max(0.0, nextafter(value, -inf)),
        ):
            options = SearchOptions(**{field: threshold})
            valid = projected._eligible_volume_windows(quotes, size, options)
            for i, keep in enumerate(valid):
                if passes_window_volume_filters(values[i:i+size],options): assert keep  # fmt: skip # noqa: E701
                if None in values[i:i+size]: assert not keep  # fmt: skip # noqa: E701


@pytest.mark.parametrize("source", list(QuerySourceType))
@pytest.mark.parametrize("flat", [False, True])
def test_chart_projections_match_the_available_native_price_shape(source, flat):
    seed = build_fixture_candidate(
        "price", "ETHUSDT", CandleInterval.ONE_DAY, 72, 0.4, 0.6
    )
    bars = list(seed.candles)
    if flat: bars = [replace(c, open=2.0, high=2.0, low=2.0, close=2.0) for c in bars]  # fmt: skip # noqa: E701
    query_bars = bars[17:41]
    feature = build_candle_window_feature(query_bars, 24)

    def load():
        assert source == QuerySourceType.DB_OHLCV
        return query_bars

    pattern = _retrieval_pattern(
        RankingWeights(0.5, 0.3, 0.2, 0, 0), feature, source, load
    )
    fields = (
        ("open", "high", "low", "close")
        if source == QuerySourceType.DB_OHLCV
        else ("close",)
    )
    columns = tuple(np.log([getattr(c, field) for c in bars]) for field in fields)
    assert pattern.channel == "chart_price" and len(pattern.columns) == len(fields)
    for size in (12, 24, 48):
        valid = np.arange(len(bars) - size + 1) % 4 != 1
        scores = projected._projected_scores(columns, pattern, size, valid)
        assert np.array_equal(np.isfinite(scores), valid)
        close_error = channels.prepare_channel_rms(feature.vector[::4], size)
        for i in np.flatnonzero(valid):
            window = bars[i : i + size]
            error = (
                chart_price_distance(query_bars, window)
                if len(fields) == 4
                else close_error(build_candle_window_feature(window, size).vector[::4])
            )
            assert scores[i] == pytest.approx(1 - error, abs=1e-12)


def test_price_proposals_follow_effective_weights_and_avoid_unavailable_candles():
    candidate = build_fixture_candidate(
        "weights", "ETHUSDT", CandleInterval.ONE_DAY, 24, 0.4, 0.6
    )
    feature = build_candle_window_feature(candidate.candles, 24)
    weights = RankingWeights(0.3, 0.2, 0.1, 0.4, 0)

    def unexpected(): pytest.fail("unexpected candle read")  # fmt: skip

    mixed = _retrieval_pattern(
        weights, feature, QuerySourceType.DB_OHLCV, lambda: candidate.candles
    )
    assert mixed.channel == "weighted" and mixed.quote_pattern is not None
    pattern = _retrieval_pattern(
        weights, feature, QuerySourceType.IMAGE_EXTRACTED, unexpected
    )
    assert pattern.columns == (tuple(feature.vector[::4]),)


@pytest.mark.parametrize(
    "source",
    [QuerySourceType.IMAGE_EXTRACTED, QuerySourceType.DB_OHLCV_WITH_IMAGE_TAIL],
)
def test_image_only_wick_retrieval_ignores_unavailable_weighted_channels(source):
    bars = build_fixture_candidate(
        "wick", "ETHUSDT", CandleInterval.ONE_HOUR, 24, 0.4, 0.6
    ).candles
    feature = build_candle_window_feature(bars, 24)

    def no_db(): pytest.fail("image shape should not read query candles")  # fmt: skip

    pure = _retrieval_pattern(RankingWeights(0, 0, 1, 0, 0), feature, source, no_db)
    mixed = _retrieval_pattern(
        RankingWeights(0, 0, 0.55, 0.35, 0.10), feature, source, no_db
    )
    assert mixed == pure and pure.channel == "wick"
    assert (
        _retrieval_pattern(RankingWeights(0, 0, 0, 1, 0), feature, source, no_db)
        is None
    )


def test_price_ranges_merge_overlapping_same_length_seeds_and_clamp_dates():
    step = timedelta(hours=1)
    first = projected._EPOCH

    def row(size, offset): return dict(market_symbol_id=3, interval_code="1h", window_size=size, window_start_time=first+offset*step)  # fmt: skip

    rows = [row(24, 13), row(12, 10), row(12, 7), row(12, 50), row(12, 92)]
    options = SearchOptions(
        start_time_from=first + 5 * step, end_time_to=first + 64 * step
    )
    expected = [(12, 5, 24), (12, 47, 64), (24, 10, 39)]
    assert [
        (
            r["native_sizes"][0],
            (r["first_open"] - first) // step,
            (r["last_open"] - first) // step,
        )
        for r in projected.indexed_price_ranges(rows, 3, options)
    ] == expected
    assert projected.indexed_price_ranges(rows, None, options) == []


def test_projected_source_overlap_preserves_boundary_and_excludes_alias_from_shortlist(
    monkeypatch,
):
    start = projected._EPOCH
    step = timedelta(hours=1)
    exclusion = QueryWindowExclusion(
        "SHIBUSDT",
        "BINANCE",
        "SPOT",
        CandleInterval.ONE_HOUR,
        start + 12 * step,
        start + 30 * step,
    )
    row = dict(
        exchange="BINANCE",
        symbol="1000SHIBUSDT",
        interval_code="1h",
        native_sizes=(12,),
        bar_count=45,
    )
    assert projected._source_overlap_bounds(dict(row, exchange=None), exclusion) is None
    assert (
        projected._source_overlap_bounds(dict(row, symbol="1INCHUSDT"), exclusion)
        is None
    )
    assert (
        projected._source_overlap_bounds(dict(row, interval_code="1d"), exclusion)
        is None
    )
    candidate = build_fixture_candidate(
        "source", "SHIBUSDT", CandleInterval.ONE_HOUR, 12, 0.4, 0.6
    )
    feature = build_candle_window_feature(candidate.candles, 12)
    pattern = _retrieval_pattern(
        RankingWeights(1, 0, 0, 0, 0),
        feature,
        QuerySourceType.IMAGE_EXTRACTED,
        lambda: [],
    )
    stamps = np.arange(45) * (step // projected._MICROSECOND)
    monkeypatch.setattr(
        projected,
        "_read_projections",
        lambda *args, **kwargs: [(stamps, (np.zeros(45),), None, None)],
    )

    def read(_db, rows):
        assert {(r["window_start_time"] - start) // step for r in rows} == {
            0,
            30,
            31,
            32,
            33,
        }
        return [[] for _ in rows]

    monkeypatch.setattr(projected, "_iter_completed_candidate_candles", read)
    projected._projected_finalists(
        None,
        [row],
        SearchOptions(query_window_exclusion=exclusion, channel_pattern=pattern),
        32,
    )


@pytest.mark.parametrize("gap", [None, 21, 34])
def test_long_volume_blocks_screen_each_eligible_start_once(monkeypatch, gap):
    step = timedelta(hours=1)
    start = projected._EPOCH
    row = dict(
        interval_code="1h",
        first_open=start,
        last_open=start + 73 * step,
        native_sizes=(12, 24),
        bar_count=74,
    )
    monkeypatch.setattr(channels, "MAX_PROJECTED_SERIES_BARS", 35)
    monkeypatch.setattr(channels, "MAX_GROUP_BARS", 160)
    requests = list(channels._projected_history_blocks(row))
    assert len(requests) > 1 and all(r["bar_count"] <= 40 for r in requests)
    seed = build_fixture_candidate(
        "volume", "BTCUSDT", CandleInterval.ONE_HOUR, 24, 0.4, 0.6
    )
    pattern = _single_channel_pattern(
        RankingWeights(0, 0, 0, 1, 0),
        build_candle_window_feature(seed.candles, 24),
        QuerySourceType.DB_OHLCV,
        lambda: seed.candles,
    )
    seen = {12: [], 24: []}

    def batches(connection, rows, options):
        for request in rows:
            first = (request["first_open"] - start) // step
            last = (request["last_open"] - start) // step
            offsets = np.array([i for i in range(first, last + 1) if i != gap])
            yield (
                request,
                (offsets * (step // projected._MICROSECOND), (offsets,), None, None),
                None,
            )

    def capture(columns, quotes, pattern, feature, size, valid, *args):
        seen[size].extend(columns[0][: len(valid)][valid])
        return np.full(len(valid), -np.inf)

    monkeypatch.setattr(projected, "_projection_batches", batches)
    monkeypatch.setattr(projected, "_price_screen", capture)
    monkeypatch.setattr(
        projected, "_iter_completed_candidate_candles", lambda db, rows: iter(())
    )
    projected._projected_finalists(
        None, requests, SearchOptions(channel_pattern=pattern), 128
    )
    for size, starts in seen.items():
        assert starts == [
            i for i in range(75 - size) if gap is None or not i <= gap < i + size
        ]


@pytest.mark.parametrize(
    ("weights", "bytes_per_bar"),
    [(RankingWeights(0, 0, 0, 1, 0), 16), (RankingWeights(0, 0, 1, 0, 0), 40)],
)
def test_only_full_resolution_channels_split_and_overlap_counts_towards_budget(
    monkeypatch,
    weights,
    bytes_per_bar,
):
    step = timedelta(hours=1)
    start = projected._EPOCH
    market = dict(
        symbol="ETHUSDT",
        exchange="BINANCE",
        market_type="SPOT",
        market_symbol_id=1,
        first_open=start,
        last_open=start + 73 * step,
    )
    bars = build_fixture_candidate(
        "budget", "ETHUSDT", CandleInterval.ONE_HOUR, 24, 0.4, 0.6
    ).candles
    feature = build_candle_window_feature(bars, 24)
    targets = [(n, [CandleInterval.ONE_HOUR]) for n in (12, 24)]
    monkeypatch.setattr(channels, "MAX_PROJECTED_SERIES_BARS", 35)
    monkeypatch.setattr(channels, "MAX_CHANNEL_BARS", 35)
    monkeypatch.setattr(channels, "MAX_GROUP_BARS", 160)

    def scope(weights, **kwargs):
        pattern = _single_channel_pattern(
            weights, feature, QuerySourceType.DB_OHLCV, lambda: bars
        )
        return channels.bounded_channel_scope(
            targets,
            SearchOptions(channel_pattern=pattern),
            lambda iv: [market],
            160_000_000,
            stream_long_series=True,
            **kwargs,
        )

    regular = scope(weights)
    assert regular.projected and all(
        "projection_start_before" in r for r in regular.requests
    )
    assert scope(weights, stride=2) is None
    assert scope(weights, include_close_time=True) is None
    wire_bytes = sum(r["bar_count"] for r in regular.requests) * bytes_per_bar
    assert wire_bytes > 74 * bytes_per_bar
    monkeypatch.setattr(channels, "MAX_PROJECTED_BYTES", wire_bytes)
    assert scope(weights) == regular
    monkeypatch.setattr(channels, "MAX_PROJECTED_BYTES", wire_bytes - 1)
    assert scope(weights) is None


def test_long_volume_falls_back_before_reads_with_little_time(monkeypatch):
    seed = build_fixture_candidate(
        "volume", "BTCUSDT", CandleInterval.ONE_HOUR, 24, 0.4, 0.6
    )
    feature = build_candle_window_feature(seed.candles, 24)
    pattern = _single_channel_pattern(
        RankingWeights(0, 0, 0, 1, 0),
        feature,
        QuerySourceType.DB_OHLCV,
        lambda: seed.candles,
    )
    monkeypatch.setattr(projected, "remaining_timeout_seconds", lambda cap: 2.0)
    monkeypatch.setattr(
        projected,
        "_projection_batches",
        lambda *args: pytest.fail("history read after reserve"),
    )
    options = SearchOptions(channel_pattern=pattern)
    assert (
        projected.projected_channel_windows(
            None, [{"projection_start_before": projected._EPOCH}], options, feature
        )
        is None
    )


def test_market_seed_reservations_bound_reads_and_preserve_explicit_restrictions():
    seed = build_fixture_candidate(
        "markets", "BTCUSDT", CandleInterval.FOUR_HOURS, 96, 0.4, 0.6
    )
    feature = build_candle_window_feature(seed.candles, 96)
    targets = [(size, (CandleInterval.FOUR_HOURS,)) for size in (72, 96, 120)]
    options = SearchOptions(
        exclude_symbols=("FOOUSDT",),
        min_total_quote_volume=50,
        end_time_to=seed.end_time,
    )
    calls = []

    def fetch(size, scoped, channel, values, *, limit):
        assert scoped == replace(
            options,
            market_types=scoped.market_types,
            candidate_intervals=(CandleInterval.FOUR_HOURS,),
        )
        assert len(values) == (size if channel == "price" else size * 4)
        calls.append((size, scoped.market_types, channel, limit))
        return []

    assert _market_price_ranges(feature, targets, options, fetch) == []
    assert {(size, markets, channel) for size, markets, channel, _ in calls} == {
        (size, (market,), channel)
        for size, _ in targets
        for market in ("SPOT", "USD_M_FUTURES")
        for channel in ("price", "structure")
    }
    assert sum((size + 6) * limit for size, _, _, limit in calls) <= 49_152
    calls.clear()
    for restricted in (
        replace(options, market_types=("SPOT",)),
        replace(options, start_time_from=seed.start_time),
    ):
        assert _market_price_ranges(feature, targets, restricted, fetch) == []
    assert not calls


@pytest.mark.parametrize(
    "source", [QuerySourceType.DB_OHLCV, QuerySourceType.IMAGE_EXTRACTED]
)
def test_related_price_ranges_select_verified_siblings_and_existing_market_histories(
    monkeypatch, source
):
    iv = CandleInterval.ONE_HOUR
    c = build_fixture_candidate("related", "1000SHIBUSDT", iv, 24, 0.4, 0.6)
    feature = build_candle_window_feature(c.candles, 24)
    pattern = _retrieval_pattern(
        RankingWeights(1, 0, 0, 0, 0), feature, source, lambda: c.candles
    )
    options = SearchOptions(channel_pattern=pattern)
    one = dict(
        market_symbol_id=1,
        exchange="BINANCE",
        symbol="SHIBUSDT",
        asset_class="crypto",
        market_type="SPOT",
        listing_id="spot-shib",
        first_open=c.start_time,
        last_open=c.end_time,
    )
    listings = [
        one,
        dict(one, market_symbol_id=2, symbol="LTCUSDT", listing_id="spot-ltc"),
        dict(one, market_symbol_id=3, symbol="TUSDT", first_open=c.end_time),
        dict(one, market_symbol_id=4, exchange="OTHER"),
        dict(one, market_symbol_id=5, asset_class="equity"),
    ]

    def history(connection, scoped, codes):
        assert scoped is options and codes == [iv.value]
        return listings

    monkeypatch.setattr(related, "history_ranges", history)
    monkeypatch.setattr(related, "_MAX_CONTEMPORARY_BARS", 0)
    actual = related.related_price_ranges(None, [c, c], iv, options)
    assert [(r["market_symbol_id"], r["bar_count"]) for r in actual] == [(1, 28)]
    monkeypatch.setattr(related, "_MAX_CONTEMPORARY_BARS", 56)
    actual = related.related_price_ranges(None, [c, c], iv, options)
    assert [(r["market_symbol_id"], r["bar_count"]) for r in actual] == [
        (1, 28),
        (2, 28),
    ]
    monkeypatch.setattr(related, "_MAX_SIBLING_BARS", 0)
    monkeypatch.setattr(related, "_MAX_CONTEMPORARY_BARS", 55)
    assert related.related_price_ranges(None, [c], iv, options) == []


def test_truncated_ties_fall_back_instead_of_claiming_complete_rank(monkeypatch):
    seed = build_fixture_candidate(
        "tie", "ETHUSDT", CandleInterval.ONE_DAY, 24, 0.4, 0.6
    )
    first = seed.candles[0]
    bars = [
        replace(
            first,
            open_time=first.open_time + timedelta(days=i),
            close_time=first.close_time + timedelta(days=i),
            quote_volume=100.0,
        )
        for i in range(300)
    ]
    query = build_candle_window_feature(bars[:24], 24)
    pattern = _single_channel_pattern(
        RankingWeights(0, 0, 0, 1, 0),
        query,
        QuerySourceType.DB_OHLCV,
        lambda: bars[:24],
    )
    row = dict(
        market_symbol_id=1,
        interval_code="1d",
        native_sizes=(24,),
        bar_count=len(bars),
        market_type="SPOT",
        symbol="ETHUSDT",
        exchange="BINANCE",
        asset_class="crypto",
    )
    stamps = np.asarray(
        [(b.open_time - projected._EPOCH) // projected._MICROSECOND for b in bars]
    )
    monkeypatch.setattr(
        projected,
        "_read_projections",
        lambda *_, **__: [
            (
                stamps,
                (np.full(len(bars), np.log1p(100.0)),),
                np.full(len(bars), 100.0),
                None,
            )
        ],
    )

    def read(_connection, rows):
        for item in rows:
            i = (item["window_start_time"] - first.open_time).days
            yield bars[i : i + 24]

    monkeypatch.setattr(projected, "_iter_completed_candidate_candles", read)
    assert (
        projected.projected_channel_windows(
            None, [row], SearchOptions(channel_pattern=pattern), query
        )
        is None
    )
