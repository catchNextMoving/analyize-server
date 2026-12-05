import sqlite3
from contextlib import ExitStack, closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from unittest.mock import Mock

import numpy as np
import pytest

from app.candle_features.encoding import build_candle_window_feature
from app.market_data.models import Candle
from app.shared.enums import CandleInterval, QuerySourceType
from app.similarity_search.adapters import postgres_channel_windows as channels
from app.similarity_search.adapters import postgres_index_windows as index_windows
from app.similarity_search.adapters import postgres_projected_windows as projected
from app.similarity_search.adapters import postgres_window_index as reader
from app.similarity_search.adapters.postgres_compact_history import sampled_start_count
from app.similarity_search.adapters.postgres_window_index import (
    _budgeted_rows,
    _competitive_cutoff,
    _eligible,
)
from app.similarity_search.adapters.projected_weighted_scores import (
    weighted_projection_scores,
)
from app.similarity_search.adapters.window_index_features import (
    BAR_TYPE,
    BINS,
    DETAIL_TYPE,
    WindowIndexQuery,
    encode_details,
    encode_windows,
)
from app.similarity_search.adapters.window_index_pages import (
    PAGE_BOUNDS,
    PAGE_RECORD,
    PageQuery,
    store_pages,
)
from app.similarity_search.execution import _retrieval_pattern
from app.similarity_search.image_price_shape import (
    landmark_error,
    landmarks,
    measured_profile_error,
    price_profile,
)
from app.similarity_search.models import ChannelPattern, SearchOptions
from app.similarity_search.ranking_models import RankingWeights
from app.similarity_search.retrieval_policy import retrieval_targets
from app.similarity_search.scoring_v2 import (
    bounded_dtw_distance,
    chart_price_channels,
    score_components,
)

STEP = 3_600_000_000
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def bars(count):
    rng = np.random.default_rng(528714)
    data = np.empty(count, dtype=BAR_TYPE)
    data["start"] = np.arange(count) * STEP
    data["end"] = data["start"] + STEP - 1000
    data["open"] = 500 + np.cumsum(rng.normal(size=count))
    data["close"] = data["open"] + rng.normal(size=count)
    data["low"] = np.minimum(data["open"], data["close"]) - rng.random(count)
    data["high"] = np.maximum(data["open"], data["close"]) + rng.random(count)
    data["quote"] = rng.lognormal(4, 1, count)
    return data


@pytest.mark.parametrize("masked", [False, True])
def test_multiframe_measured_neighbors_keep_live_tail_and_original_candidates(
    tmp_path, monkeypatch, masked
):
    iv = CandleInterval.ONE_HOUR
    (tmp_path / "1h-24.sqlite3").touch()
    conn = Mock()
    conn.execute.return_value.fetchall.return_value = [{"market_symbol_id": 1}]
    rows = [
        dict(
            index_error=i,
            market_symbol_id=1,
            interval_code="1h",
            window_size=24,
            window_start_time=EPOCH,
        )
        for i in range(4100)
    ]
    shortlist = Mock(return_value=rows)
    monkeypatch.setattr(reader, "_read_shortlist", shortlist)
    monkeypatch.setattr(reader, "_iter_completed_candidate_candles", lambda *_: ())
    monkeypatch.setattr(reader, "verified_price_candidates", lambda *_: ["original"])
    monkeypatch.setattr(reader, "_unpublished_candidates", lambda *_: ["recent"])
    project = Mock(return_value=["neighbor"])
    monkeypatch.setattr(reader, "projected_index_candidates", project)
    weights = RankingWeights(0.8, 0.1, 0.1, 0, 0)
    options = SearchOptions(
        candidate_intervals=(iv, CandleInterval.FOUR_HOURS),
        channel_pattern=ChannelPattern(
            "chart_price", ((0.0, 1.0),) * 4, weights, measured_image=True
        ),
    )
    feature = Mock(image_price_mask=(False, True) if masked else None)
    result = reader.window_index_candidates(
        conn, tmp_path, feature, [(24, (iv,))], options
    )
    if masked:
        assert result == ["original", "recent"]
        project.assert_not_called()
    else:
        assert result == ["original", "recent", "neighbor"]
        assert shortlist.call_args.args[6] == 8192
        project.assert_called_once_with(
            conn, rows, feature, options, None, radius=2, reserve_seconds=15
        )


def test_measured_profile_keeps_a_native_wick_between_sampling_points():
    channels = np.zeros((4, 1024))
    channels[1] = 1
    channels[1, 0] = 2
    spike = channels.copy()
    spike[1, 521] = 2
    expected = price_profile(channels)
    batch = np.stack((channels * 3 + 7, spike), axis=1)
    paths, envelopes = price_profile(batch)
    np.testing.assert_allclose(paths[:, 0], paths[:, 1])
    assert envelopes[0, 1, 4] > envelopes[0, 0, 4]
    distances = measured_profile_error(expected, batch, np.zeros(2))
    assert distances[0] == pytest.approx(0)
    assert distances[1] > 0
    assert distances[1] == pytest.approx(measured_profile_error(expected, spike, 0)[0])


@pytest.mark.parametrize("count", [1, 5, 8, 72])
def test_flat_measured_profiles_match_across_window_lengths(count):
    expected = price_profile(np.ones((4, 24)))
    assert measured_profile_error(expected, np.full((4, count), 5.0), 0)[
        0
    ] == pytest.approx(0)


def as_candle(row):
    return Candle(
        EPOCH + timedelta(microseconds=int(row["start"])),
        EPOCH + timedelta(microseconds=int(row["end"])),
        *(float(row[k]) for k in ("open", "high", "low", "close")),
        quote_volume=float(row["quote"]) if np.isfinite(row["quote"]) else None,
    )


@pytest.mark.parametrize("size", [12, 24, 48, 72, 96, 120, 144])
def test_native_index_summaries_follow_scalar_feature_and_preserve_gaps(size):
    data = bars(3 * size)
    data["start"][size:] += STEP
    data["end"][size:] += STEP
    data["quote"][0] = np.nan
    encoded = encode_windows(data, size, STEP)
    assert list(encoded["start"]) == [
        data["start"][0],
        *data["start"][size : 2 * size + 1],
    ]
    source = [as_candle(row) for row in data[:size]]
    channels = (
        np.asarray(chart_price_channels(source)).reshape(4 * BINS, -1).mean(axis=1)
    )
    np.testing.assert_allclose(
        encoded["chart"][0] / 255, channels, atol=0.5 / 255 + 1e-12, rtol=0
    )
    assert np.isnan(encoded["avg_quote"][0])
    feature = build_candle_window_feature(source, size)
    weights = RankingWeights(0.6, 0.1, 0.1, 0.1, 0.1)
    pattern = _retrieval_pattern(
        weights, feature, QuerySourceType.DB_OHLCV, lambda: source
    )
    assert pattern.quote_pattern is None
    query = WindowIndexQuery(feature, pattern, size)
    indices, errors = query.errors(encoded, np.inf)
    assert indices[errors.argmin()] == 0 and errors.min() < 0.004
    cutoff = np.median(errors)
    ix, pruned = query.errors(encoded, cutoff)
    assert list(ix[pruned <= cutoff]) == list(indices[errors <= cutoff])


@pytest.mark.parametrize(("query_size", "native_size"), [(24, 24), (48, 24), (24, 48)])
def test_compact_native_detail_retains_high_frequency_structure_and_volume(
    query_size, native_size
):
    data = bars(110)
    data["quote"][67] = np.nan
    sample = [as_candle(bar) for bar in data[:query_size]]
    feature = build_candle_window_feature(sample, query_size)
    weights = RankingWeights(0.1, 0.4, 0.2, 0.3, 0)
    pattern = _retrieval_pattern(
        weights, feature, QuerySourceType.DB_OHLCV, lambda: sample
    )
    windows = encode_windows(data, native_size, STEP)
    payload, raw_offsets = encode_details(data, windows["start"])
    detail = (
        np.frombuffer(payload, dtype=DETAIL_TYPE),
        np.frombuffer(raw_offsets, dtype="<u2"),
    )
    query = WindowIndexQuery(feature, pattern, native_size)
    offsets = detail[1][:8]
    structure = query.structure_error(detail[0], offsets)
    vol = query.volume_error(detail[0], offsets)
    for i in range(len(offsets)):
        candles = [as_candle(bar) for bar in data[i : i + native_size]]
        candidate = build_candle_window_feature(candles, native_size)
        components, _ = score_components(
            feature,
            candidate,
            sample,
            candles,
            QuerySourceType.DB_OHLCV,
            band_fraction=0.1,
            warp_penalty=0.05,
        )
        expected = weights.candle_shape * (
            1 - components["candle_shape"]
        ) + weights.wick * (1 - components["wick"])
        assert (
            abs(structure[i] - expected)
            <= (weights.candle_shape + weights.wick) * 0.5 / 255 + 1e-7
        )
        assert vol[i] == pytest.approx(1 - components["volume_pattern"], abs=1e-12)
    ix, errors = query.errors(windows, np.inf, detail)
    assert np.isfinite(errors).all()
    cutoff = np.quantile(errors, 0.3)
    short, pruned = query.errors(windows, cutoff, detail)
    assert list(short[pruned <= cutoff]) == list(ix[errors <= cutoff])


def test_incremental_refresh_reuses_fragmented_batches_and_invalidates_them_on_backfill(
    tmp_path, monkeypatch
):
    from scripts import build_window_index as builder

    iv = CandleInterval.ONE_HOUR
    size = 24
    continuous = bars(size)
    gapped = continuous.copy()
    gapped["start"][12:] += STEP
    gapped["end"][12:] += STEP
    encoded = []
    encode = builder.encode_windows

    def counted(*args):
        encoded.append(1)
        return encode(*args)

    monkeypatch.setattr(builder, "encode_windows", counted)

    def publish(data):
        with ExitStack() as stack:
            db = builder._open_generation(stack, tmp_path, iv, size, False)
            generation = builder._Generation(db)
            count = generation.store(1, data, size, STEP) if data is not None else 0
            generation.publish(iv, size, EPOCH, EPOCH)
            empty = db.execute("select count(*) from empty_chunks").fetchone()[0]
            stored = db.execute("select coalesce(sum(count),0) from chunks").fetchone()[
                0
            ]
            return count, stored, empty

    assert publish(gapped) == (0, 0, 1)
    assert publish(gapped) == (0, 0, 1) and len(encoded) == 1
    assert publish(continuous) == (1, 1, 0)
    assert publish(continuous) == (1, 1, 0) and len(encoded) == 2
    assert publish(gapped) == (0, 0, 1) and len(encoded) == 3
    assert publish(None) == (0, 0, 0)


def test_oversized_tail_samples_each_listing_within_the_original_budget(monkeypatch):
    size = 24
    iv = CandleInterval.ONE_HOUR
    step = timedelta(hours=1)
    pattern = ChannelPattern("chart_price", ((0.5,) * size,))
    options = SearchOptions(channel_pattern=pattern)
    rows = [
        dict(
            market_symbol_id=i,
            symbol=symbol,
            exchange="BINANCE",
            market_type="SPOT",
            first_open=EPOCH,
            last_open=EPOCH + (span - 1) * step,
            index_cutoffs={size: 0},
        )
        for i, symbol, span in (
            (1, "BTCUSDT", 1003),
            (2, "ETHUSDT", 400),
            (3, "SOLUSDT", 31),
        )
    ]
    budget = 650 * size
    monkeypatch.setattr(reader, "_TAIL_PRICE_SAMPLES", budget)
    scope = reader._tail_scope([(size, (iv,))], options, lambda _: rows, size)
    assert scope is not None
    assert sum((r["bar_count"] - size + 1) * size for r in scope.requests) <= budget
    for source in rows:
        group = [
            r
            for r in scope.requests
            if r["market_symbol_id"] == source["market_symbol_id"]
        ]
        count = (source["last_open"] - source["first_open"]) // step + 1
        assert len(group) == (4 if count > 4 * size else 1)
        assert group[-1]["last_open"] == source["last_open"]
        if len(group) == 1: assert group[0]["first_open"] == source["first_open"]  # fmt: skip # noqa: E701
        for first, second in pairwise(group): assert first["last_open"] < second["first_open"]  # fmt: skip # noqa: E701
        assert all(
            source["first_open"] <= r["first_open"]
            and r["bar_count"] >= size
            and r["index_cutoffs"] == {size: 0}
            for r in group
        )

    monkeypatch.setattr(reader, "_TAIL_PRICE_SAMPLES", 1)
    assert reader._tail_scope([(size, (iv,))], options, lambda _: rows, size) is None


def test_strided_tail_refines_eligible_neighbors_within_joint_budget(monkeypatch):
    size = 24
    pattern = ChannelPattern("chart_price", ((0.5,) * size,))
    valid = np.arange(94) % 3 != 0
    eligible = np.flatnonzero(valid)
    values = np.zeros(len(valid))
    values[eligible[4:6]] = [0.94, 0.99]
    evaluated = []

    def scored(columns, pattern, size, mask, floor, *, quotes):
        evaluated.extend(np.flatnonzero(mask))
        return np.where(mask, values, -np.inf)

    monkeypatch.setattr(projected, "_projected_scores", scored)
    scores = projected._price_screen(None, None, pattern, None, size, valid, 4, None)
    assert (
        len(set(evaluated))
        == len(evaluated)
        == channels.projected_start_budget(len(eligible), 4)
    )
    assert np.all(valid[evaluated]) and np.all(np.isneginf(scores[~valid]))
    assert np.argmax(scores) == eligible[5]
    np.testing.assert_equal(scores[evaluated], values[evaluated])


@pytest.mark.parametrize("available", [0, 1, 3, 9, 11, 24, 100])
def test_sparse_screen_scores_only_the_number_of_starts_in_prior_blocks(
    monkeypatch, available
):
    vals = np.cos(np.arange(64) / 11)
    valid = np.arange(len(vals)) % 3 != 0
    pattern = ChannelPattern("chart_price", ((0.5,) * 24,))
    evaluated = []

    def evaluate(columns, pattern, size, mask, floor, *, quotes):
        evaluated.extend(np.flatnonzero(mask))
        return np.where(mask, vals, -np.inf)

    monkeypatch.setattr(projected, "_projected_scores", evaluate)
    scores = projected._price_screen(
        None, None, pattern, None, 24, valid, 4, None, available
    )
    assert (
        len(set(evaluated)) == len(evaluated) == min(available, np.count_nonzero(valid))
    )
    np.testing.assert_equal(scores[evaluated], vals[evaluated])
    assert np.all(np.isneginf(scores[~valid]))


def test_count_sampled_starts_uses_original_bar_boundaries_after_filters():
    stamps = np.array([0, 1, 2, 3, 6, 7, 8, 9, 10, 11, 12, 13, 14]) * STEP
    size = 3
    valid = stamps[size - 1 :] - stamps[: 1 - size] == (size - 1) * STEP
    valid[6] = False

    def block(lo,hi): return dict(first_open=EPOCH+timedelta(hours=lo),last_open=EPOCH+timedelta(hours=hi))  # fmt: skip

    row = dict(sampled_blocks=[block(1, 7), block(10, 13)])
    assert sampled_start_count(row, stamps, valid, size) == 3


def test_multiple_tail_files_charge_all_lengths_and_raw_bytes(monkeypatch):
    sizes = (12, 24, 48)
    intervals = (CandleInterval.ONE_HOUR, CandleInterval.FOUR_HOURS)
    options = SearchOptions(
        channel_pattern=ChannelPattern("chart_price", ((0.5,) * 24,))
    )
    targets = [(size, intervals) for size in sizes]
    cutoffs = {size: size * STEP for size in sizes}

    def history(iv):
        step = timedelta(hours=1 if iv == intervals[0] else 4)
        return [
            dict(
                market_symbol_id=1,
                symbol="BTCUSDT",
                exchange="BINANCE",
                market_type="SPOT",
                first_open=EPOCH,
                last_open=EPOCH + 999 * step,
                index_cutoffs=cutoffs,
            )
        ]

    budget = 80000
    monkeypatch.setattr(reader, "_TAIL_PRICE_SAMPLES", budget)
    scope = reader._tail_scope(targets, options, history, 24)
    assert [r["interval_code"] for r in scope.requests] == ["1h", "4h"]
    assert all(
        r["projection_stride"] == 4
        and r["bar_count"] == 1000
        and r["index_cutoffs"] == cutoffs
        and tuple(r["native_sizes"]) == sizes
        for r in scope.requests
    )
    assert (
        sum(
            channels.projected_start_budget(
                r["bar_count"] - n + 1, r["projection_stride"]
            )
            * max(24, n)
            for r in scope.requests
            for n in sizes
        )
        <= budget
    )
    monkeypatch.setattr(channels, "MAX_GROUP_BARS", 1)
    monkeypatch.setattr(channels, "MAX_PROJECTED_BYTES", 24000)
    sampled = reader._tail_scope(targets, options, history, 24)
    assert (
        sampled is not None
        and sum(row["bar_count"] * 24 for row in sampled.requests) <= 24000
    )
    assert all(row["projection_stride"] == 1 for row in sampled.requests)


def test_native_timeframes_and_lengths_share_one_raw_budget():
    def proposal(error, interval, size):
        return dict(
            index_error=error,
            market_symbol_id=1,
            interval_code=interval,
            window_size=size,
            window_start_time=EPOCH,
        )

    rows = [
        proposal(0.5, "1h", 24),
        proposal(0.2, "4h", 48),
        proposal(0.3, "4h", 48),
        proposal(0.3, "1h", 24),
    ]
    assert _budgeted_rows(rows.copy(), 72, 5) == [rows[1], rows[3]]
    assert _budgeted_rows(rows.copy(), 144, 1) == [rows[1]]


def test_native_index_uses_saved_reads_for_distinct_starts_and_checks_each_gap(
    monkeypatch,
):
    candles = [as_candle(row) for row in bars(64)]
    step = timedelta(hours=1)

    def proposal(start, listing=1):
        return dict(
            market_symbol_id=listing,
            interval_code="1h",
            window_size=24,
            window_start_time=candles[start].open_time,
            window_end_time=candles[start].open_time + 24 * step,
        )

    base = [proposal(i) for i in range(4)]
    more = [*base, proposal(1), proposal(32), proposal(33), proposal(32, 2)]
    # Four 24-bar requests share 27 bars. Only two extra full windows fit.
    picked = index_windows.distinct_index_rows(base, more, 75, 20, 10)
    assert picked == [*base, proposal(32), proposal(33)]
    assert index_windows.distinct_index_rows(base, more, 50, 20, 10) == base
    assert index_windows.distinct_index_rows(base, more, 100, 4, 10) == base
    adjacent = [*base, proposal(33), proposal(34), proposal(35)]
    assert index_windows.distinct_index_rows(base, adjacent, 52, 20, 10) == [
        *base,
        proposal(33),
        proposal(34),
    ]
    assert index_windows.distinct_index_rows(base, adjacent, 51, 20, 10) == [
        *base,
        proposal(33),
    ]

    assert index_windows.complementary_index_rows(
        base, [*base, proposal(32), proposal(33), proposal(32, 2)], 52, 20
    ) == [*base, proposal(32), proposal(33)]
    assert index_windows.complementary_index_rows(
        base, [proposal(32), proposal(33)], 51, 20
    ) == [*base, proposal(32)]
    assert index_windows.complementary_index_rows(base, [proposal(32)], 100, 4) == base

    requests = []

    def load(_db, rows):
        requests.extend(rows)
        for r in rows:
            yield [
                b
                for i, b in enumerate(candles)
                if i != 2
                and r["window_start_time"] <= b.open_time < r["window_end_time"]
            ]

    monkeypatch.setattr(index_windows, "_iter_completed_candidate_candles", load)
    found = list(index_windows.read_distinct_windows(None, [*picked, proposal(32, 2)]))
    assert len(requests) == 3
    assert [r for r, _ in found] == [
        proposal(3),
        proposal(32),
        proposal(33),
        proposal(32, 2),
    ]
    assert all(len(window) == 24 for _, window in found)


def test_flat_and_missing_volume_follow_market_and_time_bounds():
    data = bars(16)
    for name in ("open","high","low","close"): data[name] = 15  # fmt: skip # noqa: E701
    data["quote"] = 7
    data["quote"][0] = np.nan
    windows = encode_windows(data, 12, STEP)
    assert np.all(windows["std"] == 0) and np.all(windows["close"] == 128)
    assert np.all(windows["upper"] == 0) and np.all(windows["direction"] == 0)
    opts = SearchOptions(
        min_avg_quote_volume=7,
        min_max_quote_volume=7,
        min_total_quote_volume=84,
        min_volume_spike_ratio=1,
    )
    assert list(_eligible(windows, opts, None, 12)["start"]) == list(
        windows["start"][1:]
    )
    opts = replace(
        opts, end_time_to=EPOCH + timedelta(microseconds=int(windows["end"][2]))
    )
    assert list(_eligible(windows, opts, (0, 2 * STEP), 12)["start"]) == [2 * STEP]
    assert not len(
        _eligible(windows, replace(opts, min_volume_spike_ratio=1.01), None, 12)
    )


@pytest.mark.parametrize(
    "source,measured",
    [
        (QuerySourceType.DB_OHLCV, False),
        (QuerySourceType.IMAGE_EXTRACTED, False),
        (QuerySourceType.IMAGE_EXTRACTED, True),
    ],
)
@pytest.mark.parametrize(
    "weights",
    [RankingWeights(0.2, 0.16, 0.32, 0.2, 0.12), RankingWeights(0, 0.5, 0.25, 0.25, 0)],
)
@pytest.mark.parametrize("native_size", [12, 24, 48])
@pytest.mark.parametrize("query_size", [19, 24])
def test_weighted_screen_only_omits_the_elastic_price_penalty(
    source, measured, weights, native_size, query_size
):
    data = bars(58)
    data["quote"][27] = np.nan
    query = [as_candle(row) for row in data[:query_size]]
    feature = build_candle_window_feature(query, 24)
    if measured: feature = replace(feature, image_price_channels=chart_price_channels(query))  # fmt: skip # noqa: E701
    pattern = _retrieval_pattern(weights, feature, source, lambda: query)
    assert pattern.measured_image == measured
    assert pattern.channel == "weighted"
    columns = [data[field] for field in ("open", "high", "low", "close")]
    valid = np.ones(len(data) - native_size + 1, dtype=bool)
    valid[1] = False
    proposed = weighted_projection_scores(
        columns, data["quote"], pattern, feature, native_size, valid
    )
    assert proposed[1] == -np.inf
    for i in np.flatnonzero(valid):
        candidate = [as_candle(row) for row in data[i : i + native_size]]
        cf = build_candle_window_feature(candidate, native_size)
        components, active = score_components(
            feature,
            cf,
            query,
            candidate,
            source,
            band_fraction=0.1,
            warp_penalty=0.05,
            volume_price_share=weights.volume_price_share,
        )
        elastic = bounded_dtw_distance(feature.vector[::4], cf.vector[::4])
        elastic_share = 0.1 if measured and query_size == feature.window_size else 0.2
        optimistic = (
            sum(components[k] * getattr(weights, k) for k in active)
            + elastic_share * weights.price_shape * elastic
        )
        assert proposed[i] == pytest.approx(
            optimistic / sum(getattr(weights, k) for k in active), abs=1e-10
        )


@pytest.mark.parametrize("size", [12, 24, 48])
@pytest.mark.parametrize(
    "weights",
    [RankingWeights(0, 0, 1, 0, 0), RankingWeights(0.82, 0.07, 0.07, 0.02, 0.02)],
)
def test_observed_image_slots_have_identical_projection_and_serving_scores(
    size, weights
):
    data = bars(58)
    query = [as_candle(r) for r in data[:24]]
    mask = tuple(i not in {3, 8, 17} for i in range(len(query)))
    observed = [c for c, keep in zip(query, mask, strict=True) if keep]
    feature = replace(
        build_candle_window_feature(query, 24),
        image_price_mask=mask,
        image_price_channels=chart_price_channels(observed),
    )
    source = QuerySourceType.IMAGE_EXTRACTED
    pattern = _retrieval_pattern(weights, feature, source, lambda: None)
    columns = [data[f] for f in ("open", "high", "low", "close")]
    valid = np.ones(len(data) - size + 1, dtype=bool)
    valid[2] = False
    scores = weighted_projection_scores(
        columns, None, pattern, feature, size, valid, alignment=(0.1, 0.05)
    )
    assert scores[2] == -np.inf
    if size == 24: assert scores[0] == pytest.approx(1)  # fmt: skip # noqa: E701
    for i in np.flatnonzero(valid):
        candles = [as_candle(row) for row in data[i : i + size]]
        components, active = score_components(
            feature,
            build_candle_window_feature(candles, size),
            [],
            candles,
            source,
            band_fraction=0.1,
            warp_penalty=0.05,
        )
        expected = sum(getattr(weights, k) * components[k] for k in active) / sum(
            getattr(weights, k) for k in active
        )
        assert scores[i] == pytest.approx(expected, abs=1e-12)


def test_measured_turn_timing_and_prominence_remain_finite_for_flat_and_multiple_peaks():
    time = np.linspace(0, 1, 97)
    early = np.maximum(0, 1 - 6 * abs(time - 0.25))
    late = early[::-1]
    plateau = np.minimum(early, 0.6)
    flat = np.full_like(time, 0.5)
    batch = landmarks([early, late, plateau, flat])
    distances = landmark_error(landmarks(early), batch)
    assert distances[0] == pytest.approx(0)
    assert 0 < distances[2] < distances[1] <= 1
    assert np.isfinite(distances).all()
    assert landmark_error(landmarks(flat), landmarks(flat))[0] == 0


def test_image_query_uses_available_shape_channels_only():
    data = bars(60)
    src = [as_candle(row) for row in data[:24]]
    feat = build_candle_window_feature(src, 24)

    def reject_loader(): pytest.fail("image retrieval should use the image feature")  # fmt: skip

    weights = RankingWeights(0.7, 0.1, 0.1, 0.05, 0.05)
    pattern = _retrieval_pattern(
        weights, feat, QuerySourceType.IMAGE_EXTRACTED, reject_loader
    )
    index = encode_windows(data, 24, STEP)
    _, errors = WindowIndexQuery(feat, pattern, 24).errors(index, np.inf)
    assert errors.argmin() == 0
    index["avg_quote"] = np.nan
    index["std"] = 0
    np.testing.assert_equal(
        errors, WindowIndexQuery(feat, pattern, 24).errors(index, np.inf)[1]
    )


@pytest.mark.parametrize(
    ("source", "query_size", "detailed"),
    [
        (QuerySourceType.DB_OHLCV, 24, False),
        (QuerySourceType.IMAGE_EXTRACTED, 24, False),
        (QuerySourceType.DB_OHLCV, 24, True),
        (QuerySourceType.DB_OHLCV, 48, True),
    ],
)
def test_page_bounds_keep_every_leaf_containing_an_admissible_score(
    source, query_size, detailed
):
    data = bars(1600)
    data["quote"][113:125] = np.nan
    size = 24
    candles = [as_candle(row) for row in data[360 : 360 + query_size]]
    feature = build_candle_window_feature(candles, query_size)
    weights = (
        RankingWeights(0.25, 0.2, 0.1, 0.35, 0.1)
        if detailed
        else RankingWeights(0.82, 0.07, 0.07, 0.02, 0.02)
    )
    pattern = _retrieval_pattern(weights, feature, source, lambda: candles)
    query = WindowIndexQuery(feature, pattern, size)
    page_query = PageQuery(query, detailed)
    windows = encode_windows(data, size, STEP)
    raw, offset_blob = encode_details(data, windows["start"])
    native = np.frombuffer(raw, dtype=DETAIL_TYPE)
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("create table pages(id integer primary key,payload blob)")
        bounds = np.frombuffer(
            store_pages(db, windows, np.frombuffer(offset_blob, dtype="<u2")),
            dtype=PAGE_BOUNDS,
        )
        ids = set()
        for page_id, payload in db.execute("select id,payload from pages"):
            records = np.frombuffer(payload, dtype=PAGE_RECORD)
            ids.update(records["start"])
            detail = (native, records["offset"]) if detailed else None
            _, errors = query.errors(records, np.inf, detail)
            assert page_id in page_query.pages(bounds, errors.min())
        assert ids == set(windows["start"])
        assert len(page_query.pages(bounds, 0.001)) < len(bounds)


def test_shared_cutoff_preserves_the_budgeted_union_across_lengths_and_ties():
    rng = np.random.default_rng(91752)
    for budget in (49, 96, 143, 257):
        for cap in (3, 11, 40):
            files = []
            for group in range(12):
                size = int(rng.choice([12, 24, 48]))
                rows = [
                    dict(
                        index_error=int(rng.integers(0, 15)) / 16,
                        market_symbol_id=int(rng.integers(50)),
                        interval_code=str(group),
                        window_size=size,
                        window_start_time=i,
                    )
                    for i in range(36)
                ]
                files.append((size, rows))
            complete = [r for _, rows in files for r in rows]
            retained = []
            for size, rows in sorted(files, key=lambda pair: pair[0]):
                cutoff = _competitive_cutoff(retained, size, budget, cap)
                retained.extend(
                    _budgeted_rows(
                        [r for r in rows if r["index_error"] <= cutoff], budget, cap
                    )
                )
            assert _budgeted_rows(retained, budget, cap) == _budgeted_rows(
                complete, budget, cap
            )


def test_two_index_orderings_keep_the_exact_prefix_of_each_compressed_score(
    monkeypatch,
):
    size, limit = 24, 11
    data = bars(1800)
    sample = [as_candle(row) for row in data[911:947]]
    weights = RankingWeights(1, 0, 0, 0, 0)
    feature = build_candle_window_feature(sample)
    pattern = _retrieval_pattern(
        weights, feature, QuerySourceType.DB_OHLCV, lambda: sample
    )
    query = WindowIndexQuery(feature, pattern, size)
    options = SearchOptions(channel_pattern=pattern)
    windows = encode_windows(data, size, STEP)
    indices, coarse = query.errors(windows, np.inf)
    turns = query.turn_errors(windows[indices], coarse)
    assert np.all(turns >= coarse)
    catalog = {1: dict(market_symbol_id=1, symbol="BTCUSDT", market_type="SPOT")}
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
            create table manifest(version, interval, size, through);
            insert into manifest values(1,'1h',24,null);
            create table listings(id,symbol,market);
            insert into listings values(1,'BTCUSDT','SPOT');
            create table chunks(id,first,last,count,payload);
        """)
        for part in np.array_split(windows, 9):
            db.execute(
                "insert into chunks values(?,?,?,?,?)",
                (
                    1,
                    int(part["start"][0]),
                    int(part["end"][-1]),
                    len(part),
                    part.tobytes(),
                ),
            )
        db.commit()
        alternate = []
        primary = reader._shortlist(
            db,
            catalog,
            feature,
            CandleInterval.ONE_HOUR,
            size,
            options,
            limit,
            np.inf,
            {},
            alternate,
        )
        db.rollback()
        broad = replace(
            options,
            candidate_intervals=(CandleInterval.ONE_HOUR, CandleInterval.ONE_DAY),
        )
        monkeypatch.setattr(
            reader, "remaining_timeout_seconds", lambda limit: min(9, limit)
        )
        coverage = {}
        assert (
            reader._shortlist(
                db,
                catalog,
                feature,
                CandleInterval.ONE_HOUR,
                size,
                broad,
                limit,
                np.inf,
                coverage,
            )
            == []
        )
        assert coverage == {}
        db.rollback()
        db.execute("update manifest set through='2025-01-01T00:00:00+00:00'")
        db.commit()
        reserves = iter([10, 10, 9])

        def remaining(seconds): return next(reserves) if seconds == reader._RANKING_RESERVE_SECONDS else seconds  # fmt: skip

        monkeypatch.setattr(reader, "remaining_timeout_seconds", remaining)
        partial_alternate = []
        partial = reader._shortlist(
            db,
            catalog,
            feature,
            CandleInterval.ONE_HOUR,
            size,
            broad,
            limit,
            np.inf,
            coverage,
            partial_alternate,
        )
        prefix = np.concatenate(np.array_split(windows, 9)[:2])
        ix, prefix_errors = query.errors(prefix, np.inf)
        for rows, errors in (
            (partial, prefix_errors),
            (partial_alternate, query.turn_errors(prefix[ix], prefix_errors)),
        ):
            expected = prefix["start"][ix[np.argsort(errors, kind="stable")[:limit]]]
            assert [reader._micros(r["window_start_time"]) for r in rows] == list(
                expected
            )
        assert coverage == {}
    for actual, errors in ((primary, coarse), (alternate, turns)):
        expected = windows["start"][indices[np.argsort(errors, kind="stable")[:limit]]]
        assert [reader._micros(r["window_start_time"]) for r in actual] == list(
            expected
        )


def test_period_horizon_excludes_only_impossible_native_lengths_and_intervals():
    feature = build_candle_window_feature([as_candle(row) for row in bars(96)], 96)
    intervals = (
        CandleInterval.ONE_HOUR,
        CandleInterval.ONE_DAY,
        CandleInterval.ONE_WEEK,
    )
    end = EPOCH + timedelta(days=95)
    options = SearchOptions(start_time_from=EPOCH, end_time_to=end)
    targets = dict(retrieval_targets(feature, intervals, options))
    assert targets[72] == intervals[:2]
    assert targets[96] == targets[120] == intervals[:1]
    later = replace(options, end_time_to=end + timedelta(microseconds=1))
    assert dict(retrieval_targets(feature, intervals, later))[96] == intervals[:2]
    assert all(
        group == intervals
        for _, group in retrieval_targets(
            feature, intervals, replace(options, end_time_to=None)
        )
    )
