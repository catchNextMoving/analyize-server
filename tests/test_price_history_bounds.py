from dataclasses import replace
from datetime import UTC, datetime, timedelta
from math import exp, nextafter
from random import Random
from unittest.mock import Mock

import numpy as np
import pytest

from app.candle_features.encoding import build_candle_window_feature
from app.market_data.models import Candle
from app.shared.enums import CandleInterval, QuerySourceType
from app.similarity_search.adapters import postgres_price_history as history
from app.similarity_search.adapters.mixed_history_bounds import (
    MixedHistoryBlock,
    MixedHistoryBounds,
)
from app.similarity_search.adapters.postgres_v2 import (
    PostgresV2CandidateSearchRepository,
)
from app.similarity_search.adapters.price_history_bounds import (
    PriceHistoryBounds,
    log_price_columns,
)
from app.similarity_search.execution import _retrieval_pattern
from app.similarity_search.models import RankingWeights, SearchOptions
from app.similarity_search.scoring_v2 import (
    chart_price_distance,
    price_shape_similarity,
    score_components,
)

PRICE = RankingWeights(1, 0, 0, 0, 0)
START = datetime(2024, 1, 1, tzinfo=UTC)


def candles(seed, count, regime):
    rng = Random(seed)
    last = 12.0
    out = []
    for i in range(count):
        close = last * exp(rng.uniform(-0.03, 0.03))
        if regime=="ulp": close=nextafter(last,rng.choice([0.,20.]))  # fmt: skip # noqa: E701
        if regime=="flat": close=last  # fmt: skip # noqa: E701
        start = START + timedelta(minutes=i * 5)
        out.append(
            Candle(
                start,
                start + timedelta(minutes=5) - timedelta(milliseconds=1),
                last,
                max(last, close),
                min(last, close),
                close,
            )
        )
        last = close
    return out


@pytest.mark.parametrize("regime", ["regular", "ulp", "flat"])
@pytest.mark.parametrize(
    ("native", "source_count", "query_size"),
    [(24, 19, 24), (48, 67, 72), (96, 67, 72), (144, 128, 144)],
)
def test_bin_score_is_an_upper_bound_with_interpolation_and_flat_channels(
    regime, native, source_count, query_size
):
    source = candles(35, source_count, regime)
    feature = build_candle_window_feature(source, query_size)
    pattern = _retrieval_pattern(
        PRICE, feature, QuerySourceType.DB_OHLCV, lambda: source
    )
    bars = candles(83, native + 12, regime)
    prices = np.array(
        [[getattr(c, key) for c in bars] for key in ("open", "high", "low", "close")]
    )
    bounds = PriceHistoryBounds(feature, pattern, native).upper_scores(
        log_price_columns(prices)
    )
    for i, upper in enumerate(bounds):
        window = bars[i : i + native]
        other = build_candle_window_feature(window, native)
        actual = price_shape_similarity(
            feature.vector[::4],
            other.vector[::4],
            chart_distance=chart_price_distance(source, window),
        )
        assert actual <= upper + 1e-6


@pytest.mark.parametrize(
    "regime", ["regular", "ulp", "flat", "tiny_volume", "missing", "outlier"]
)
@pytest.mark.parametrize(
    ("source_count", "query_size", "native"),
    [(35, 24, 48), (60, 72, 48), (85, 96, 96), (132, 144, 120)],
)
def test_sliding_mixed_upper_covers_the_scalar_score(
    regime, source_count, query_size, native
):
    rng = Random(93)

    def market(seed, count):
        bars = candles(seed, count, regime)
        for i, bar in enumerate(bars):
            volume = rng.uniform(0.1, 10)
            if regime=="tiny_volume": volume *= 1e-200  # fmt: skip # noqa: E701
            if regime=="flat": volume = 1e200  # fmt: skip # noqa: E701
            if regime=="missing" and seed==31 and i==native//2: volume=None  # fmt: skip # noqa: E701
            if regime=="outlier" and i==0: bar=replace(bar,high=1e280,low=1e-270)  # fmt: skip # noqa: E701
            if regime=="regular": bar=replace(bar,high=bar.high+rng.random(),low=bar.low-rng.random())  # fmt: skip # noqa: E701
            bars[i] = replace(bar, quote_volume=volume)
        return bars

    source = market(16, source_count)
    bars = market(31, native + 5)
    feature = build_candle_window_feature(source, query_size)
    source_type = QuerySourceType.DB_OHLCV
    weights = RankingWeights(0.23, 0.13, 0.17, 0.28, 0.19)
    pattern = _retrieval_pattern(weights, feature, source_type, lambda: source)
    prices = np.array(
        [[getattr(b, key) for b in bars] for key in ("open", "high", "low", "close")]
    )
    block = MixedHistoryBlock(
        prices, np.array([b.quote_volume for b in bars], dtype=float)
    )
    bounds = MixedHistoryBounds(feature, pattern, native).upper_scores(block)
    assert np.all(np.isfinite(bounds))
    if regime == "regular":
        loose = MixedHistoryBounds(
            feature, replace(pattern, turnover_cdf=None), native
        ).upper_scores(block)
        allowed = np.arange(len(bounds)) % 2 == 0
        refined = MixedHistoryBounds(feature, pattern, native).upper_scores(
            block, valid_starts=allowed
        )
        assert np.any(bounds < loose - 1e-6)
        np.testing.assert_allclose(refined[allowed], bounds[allowed])
        np.testing.assert_allclose(refined[~allowed], loose[~allowed])
    for i, upper in enumerate(bounds):
        window = bars[i : i + native]
        components, active = score_components(
            feature,
            build_candle_window_feature(window, native),
            source,
            window,
            source_type,
            band_fraction=0.1,
            warp_penalty=0.05,
        )
        exact = sum(getattr(weights, key) * components[key] for key in active) / sum(
            getattr(weights, key) for key in active
        )
        assert upper + 1e-8 >= exact
        if regime=="regular": assert upper-exact <= 0.2*weights.price_shape+1e-6  # fmt: skip # noqa: E701


def test_leader_memory_cutoff_keeps_a_bound_for_ties_across_blocks(monkeypatch):
    monkeypatch.setattr(history, "_MAX_STARTS", 3)
    leaders = history.HistoryLeaders()
    valid = np.ones(4, dtype=bool)
    leaders.add(np.array([0.94, 0.92, 0.92, 0.8]), np.arange(4), 0, 24, valid)
    leaders.add(np.array([0.89, 0.95, 0.92, 0.7]), np.arange(4), 1, 48, valid)
    assert sorted(leaders.rows["upper"]) == [0.92, 0.94, 0.95]
    assert leaders.omitted == 0.92


@pytest.mark.parametrize("count,size", [(24, 24), (48, 24), (65, 24), (204, 144)])
def test_rolling_extrema_match_every_inclusive_native_window(count, size):
    from app.similarity_search.adapters.price_history_bounds import _rolling_extreme

    values = np.random.default_rng(3489).permutation(count).astype(float)
    for operation in (np.minimum, np.maximum):
        actual = _rolling_extreme(values, size, operation)
        assert np.array_equal(
            actual,
            [operation.reduce(values[i : i + size]) for i in range(count - size + 1)],
        )


def test_leader_verification_preserves_the_native_fallback_deadline(monkeypatch):
    leaders = history.HistoryLeaders()
    leaders.add(np.array([0.98]), np.array([0]), 0, 24, np.array([True]))
    monkeypatch.setattr(history, "remaining_timeout_seconds", lambda _: 25.0)
    assert history._rank_leaders(None, leaders, [], None, None, None, 38) is None


def test_other_interval_floor_keeps_potential_rounded_ties():
    leaders = history.HistoryLeaders(0.82)
    leaders.add(
        np.array([0.81, 0.8199995, 0.82, 0.89]),
        np.arange(4),
        0,
        24,
        np.ones(4, dtype=bool),
    )
    assert list(leaders.rows["start"]) == [1, 2, 3]
    assert leaders.omitted == -float("inf")


def test_dated_image_checks_raw_history_with_partial_and_complete_indexes(tmp_path):
    bars = candles(3, 24, "regular")
    feature = replace(
        build_candle_window_feature(bars), image_price_channels=((0.5,) * 24,) * 4
    )
    frames = (
        CandleInterval.FIVE_MINUTES,
        CandleInterval.ONE_HOUR,
        CandleInterval.ONE_WEEK,
    )
    options = SearchOptions(
        candidate_intervals=frames,
        start_time_from=START,
        end_time_to=START + timedelta(days=2),
        channel_pattern=_retrieval_pattern(
            PRICE, feature, QuerySourceType.IMAGE_EXTRACTED, lambda: []
        ),
    )
    factory = Mock()
    repo = PostgresV2CandidateSearchRepository(factory, window_index_root=tmp_path)
    (tmp_path / "5m-24.sqlite3").touch()
    args = feature, frames[0], options, (0.1, 0.05), Mock()
    assert repo.search_price_history(*args) is factory.run_read.return_value
    (tmp_path / "1h-24.sqlite3").touch()
    assert repo.search_price_history(*args) is factory.run_read.return_value
    assert factory.run_read.call_count == 2


def test_supported_catalog_scopes_require_native_query_geometry():
    bars = candles(11, 24, "regular")
    feature = build_candle_window_feature(bars, 24)
    options = SearchOptions(
        channel_pattern=_retrieval_pattern(
            PRICE, feature, QuerySourceType.DB_OHLCV, lambda: bars
        )
    )
    assert history.supports_history_search(options)
    assert history.supports_history_search(
        replace(options, include_symbols=("SOLUSDT",))
    )
    assert not history.supports_history_search(replace(options, start_time_from=START))
    assert not history.supports_history_search(replace(options, channel_pattern=None))

    image = replace(
        options,
        candidate_intervals=(CandleInterval.ONE_HOUR,),
        start_time_from=START,
        end_time_to=START + timedelta(days=14),
        channel_pattern=_retrieval_pattern(
            PRICE, feature, QuerySourceType.IMAGE_EXTRACTED, lambda: []
        ),
    )
    dated_db = replace(image, channel_pattern=options.channel_pattern)
    assert history.supports_history_search(dated_db)
    intervals = (CandleInterval.FIVE_MINUTES, CandleInterval.ONE_HOUR)
    assert history.supports_history_search(
        replace(dated_db, candidate_intervals=intervals)
    )
    assert not history.supports_history_search(
        replace(image, candidate_intervals=intervals)
    )
    assert not history.supports_history_search(
        replace(dated_db, candidate_intervals=())
    )
    assert not history.supports_history_search(replace(dated_db, end_time_to=None))
    assert history.supports_history_search(image)
    assert not history.supports_history_search(replace(image, end_time_to=None))
    assert not history.supports_history_search(replace(image, start_time_from=None))
    assert not history.supports_history_search(replace(image, candidate_intervals=()))
    measured = replace(
        image,
        start_time_from=None,
        channel_pattern=replace(
            image.channel_pattern, measured_image=True, columns=((0.5,) * 24,) * 4
        ),
    )
    assert history.supports_history_search(measured)
    assert history.supports_history_search(replace(measured, end_time_to=None))
    assert history.supports_history_search(
        replace(measured, start_time_from=START, end_time_to=None)
    )
    assert not history.supports_history_search(
        replace(measured, candidate_intervals=intervals)
    )
    assert history.supports_history_search(
        replace(measured, start_time_from=START, candidate_intervals=intervals)
    )
