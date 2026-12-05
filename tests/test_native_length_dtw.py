from dataclasses import replace
from datetime import datetime, timedelta, timezone
from math import isfinite, sin, sqrt

import pytest

from app.candle_features.models import (
    FEATURE_VERSION,
    SUPPORTED_WINDOW_SIZES,
    WindowFeature,
)
from app.market_data.listings import candidate_listing_from_market
from app.market_data.models import Candle
from app.shared.enums import CandleInterval, QuerySourceType, SearchProfile
from app.similarity_search import scoring_v2
from app.similarity_search.models import CandidateSegment
from app.similarity_search.ranking import RankingService
from app.similarity_search.ranking_models import RankingWeights
from app.similarity_search.ranking_v2 import V2RankingStrategy

SIZES = SUPPORTED_WINDOW_SIZES
PAIRS = [(left, right) for left in SIZES for right in SIZES]


def _curve(size):
    return [0.5 + 0.3 * sin(i / (size - 1) * 7) for i in range(size)]


def _feature(size):
    return WindowFeature(
        size,
        size * 4,
        FEATURE_VERSION,
        tuple(v for price in _curve(size) for v in (price, 0.2, 0.1, 0.1)),
    )


def _candles(size):
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    return [
        Candle(
            open_time=start + timedelta(hours=i),
            close_time=start + timedelta(hours=i + 1),
            open=100 + price,
            high=102 + price,
            low=98 + price,
            close=100 + price,
            volume=10,
            quote_volume=1000 + price,
        )
        for i, price in enumerate(_curve(size))
    ]


@pytest.mark.parametrize("size", SIZES)
def test_every_supported_window_keeps_native_samples_in_dtw(monkeypatch, size):
    feature = _feature(size)
    original = scoring_v2.bounded_dtw_distance
    seen = []

    def observe(left, right, **policy):
        seen.append((list(left), list(right)))
        return original(left, right, **policy)

    monkeypatch.setattr(scoring_v2, "bounded_dtw_distance", observe)
    components, active = scoring_v2.score_components(
        feature,
        feature,
        [],
        [],
        QuerySourceType.IMAGE_EXTRACTED,
        band_fraction=0.1,
        warp_penalty=0.05,
    )
    assert seen == [(list(feature.vector[::4]), list(feature.vector[::4]))]
    assert components["price_shape"] == pytest.approx(1)
    assert active == {"price_shape", "candle_shape", "wick"}


@pytest.mark.parametrize(("left_size", "right_size"), PAIRS)
def test_all_supported_length_pairs_are_symmetric_and_length_neutral(
    left_size, right_size
):
    left, right = _curve(left_size), _curve(right_size)
    forward = scoring_v2.bounded_dtw_distance(left, right)
    backward = scoring_v2.bounded_dtw_distance(right, left)
    assert isfinite(forward)
    assert forward == pytest.approx(backward)
    assert 0 <= forward < 0.16
    # A required length change is not a penalty for a perfectly flat match.
    assert scoring_v2.bounded_dtw_distance(
        [0.2] * left_size, [0.2] * right_size
    ) == pytest.approx(0, abs=1e-8)
    # Constant error has the same RMS scale at every pair of lengths.
    assert scoring_v2.bounded_dtw_distance(
        [0.2] * left_size, [0.5] * right_size
    ) == pytest.approx(0.3)


@pytest.mark.parametrize(("left_size", "right_size"), PAIRS)
def test_ranking_accepts_every_supported_native_length_pair(left_size, right_size):
    candles = _candles(right_size)
    candidate = CandidateSegment(
        candidate_id="native-pair",
        listing=candidate_listing_from_market(
            exchange="BINANCE", market_type="SPOT", symbol="BTCUSDT"
        ),
        interval=CandleInterval.ONE_HOUR,
        search_profile=SearchProfile.FIXED_WINDOW,
        window_size=right_size,
        start_time=candles[0].open_time,
        end_time=candles[-1].close_time,
        candles=candles,
        vector_distance=0,
        persisted_feature=_feature(right_size),
    )
    [ranked] = RankingService(V2RankingStrategy()).rerank(
        query_candles=_candles(left_size),
        candidates=[candidate],
        weights=RankingWeights(),
        query_feature=_feature(left_size),
    )
    assert isfinite(ranked.score)
    assert 0 <= ranked.score <= 1
    assert ranked.scores.price_shape > 0.75
    assert ranked.scores.candle_shape == pytest.approx(1)
    assert ranked.scores.wick == pytest.approx(1)
    assert ranked.scores.volume_pattern > 0.9


def test_chart_distance_preserves_price_scale_and_detects_a_misplaced_wick():
    candles = _candles(24)
    scaled = [
        replace(
            c, open=c.open * 19, high=c.high * 19, low=c.low * 19, close=c.close * 19
        )
        for c in candles
    ]
    assert scoring_v2.chart_price_distance(candles, scaled) == pytest.approx(
        0, abs=1e-12
    )
    scaled[10] = replace(scaled[10], high=scaled[10].high * 1.2)
    assert scoring_v2.chart_price_distance(candles, scaled) > 0.15


def test_nearly_flat_turns_are_insensitive_to_rounding():
    left = [0.5 + (index % 2) * 0.0001 for index in range(24)]
    assert scoring_v2.price_shape_similarity(left, left[::-1]) > 0.999


def test_144_point_single_candle_detail_is_not_smoothed_to_96():
    flat = [0.0] * 144
    spike = list(flat)
    spike[1] = 1
    expected = 1 - 0.9 / sqrt(144)
    assert scoring_v2.price_shape_similarity(
        spike, flat, band_fraction=0
    ) == pytest.approx(expected)


@pytest.mark.parametrize("size", SIZES)
def test_zero_band_matches_native_rms_without_optional_time_warp(size):
    left = _curve(size)
    right = [0.5] * size
    assert scoring_v2.bounded_dtw_distance(
        left, right, band_fraction=0
    ) == pytest.approx(scoring_v2.rms_distance(left, right))


@pytest.mark.parametrize("size", SIZES)
def test_band_scales_with_window_and_does_not_reverse_price_direction(size):
    left = [float(i >= size // 2) for i in range(size)]
    shift = max(1, (size - 1) // 10)
    right = [float(i >= size // 2 + shift) for i in range(size)]
    assert scoring_v2.bounded_dtw_distance(
        left, right
    ) < scoring_v2.bounded_dtw_distance(left, right, band_fraction=0)
    increasing = [i / (size - 1) for i in range(size)]
    assert (
        scoring_v2.price_shape_similarity(increasing, increasing)
        > scoring_v2.price_shape_similarity(increasing, increasing[::-1]) + 0.4
    )


@pytest.mark.parametrize(("left_size", "right_size"), [(12, 144), (48, 72), (96, 120)])
def test_unequal_lengths_keep_both_endpoints_anchored(left_size, right_size):
    left = [0.0] * left_size
    right = [0.0] * right_size
    right[0] = right[-1] = 1
    assert (
        scoring_v2.bounded_dtw_distance(left, right)
        >= sqrt(2 / max(left_size, right_size)) - 1e-9
    )


@pytest.mark.parametrize(
    ("left", "right"),
    [([], [0]), ([0], []), ([float("nan")], [0]), ([0], [float("inf")])],
)
def test_dtw_rejects_empty_or_non_finite_prices(left, right):
    with pytest.raises(ValueError):
        scoring_v2.bounded_dtw_distance(left, right)


@pytest.mark.parametrize(
    ("left", "right"), [([0], [0]), ([0], [0] * 12), ([0] * 72, [0])]
)
def test_degenerate_flat_series_has_a_finite_anchored_match(left, right):
    assert scoring_v2.bounded_dtw_distance(left, right) == pytest.approx(0, abs=1e-8)


def test_scaled_band_remains_connected_without_optional_warp_for_unequal_lengths():
    assert isfinite(
        scoring_v2.bounded_dtw_distance(_curve(72), _curve(120), band_fraction=0)
    )


def test_larger_band_cannot_hide_a_displaced_turn_without_cost():
    left = [float(i >= 40) for i in range(120)]
    right = [float(i >= 70) for i in range(120)]
    tight = scoring_v2.bounded_dtw_distance(left, right, band_fraction=0.1)
    wider = scoring_v2.bounded_dtw_distance(left, right, band_fraction=0.25)
    assert tight > wider > 0
