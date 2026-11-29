from datetime import datetime, timedelta, timezone

import pytest

from app.candle_features.encoding import (
    build_candle_window_feature,
    build_feature_point_window_feature,
    choose_window_size,
    embedding_dimension,
)
from app.candle_features.models import (
    FEATURE_VERSION,
    WINDOW_STRIDES,
    CandleFeaturePoint,
)
from app.market_data.models import Candle


def test_choose_window_size_uses_nearest_supported_size() -> None:
    assert choose_window_size(37) == 48
    assert choose_window_size(82) == 72
    assert choose_window_size(84) == 72
    assert choose_window_size(85) == 96
    assert choose_window_size(108) == 96
    assert choose_window_size(109) == 120
    assert choose_window_size(132) == 120
    assert choose_window_size(133) == 144
    assert choose_window_size(243) == 144


def test_new_fixed_window_sizes_have_expected_embedding_dimensions() -> None:
    assert embedding_dimension(72) == 288
    assert embedding_dimension(120) == 480
    assert embedding_dimension(144) == 576


def test_window_size_above_144_remains_unsupported() -> None:
    with pytest.raises(ValueError, match="unsupported window_size: 168"):
        embedding_dimension(168)


def test_fixed_window_strides_use_twelve_from_48_onward() -> None:
    assert WINDOW_STRIDES == {
        12: 4,
        24: 8,
        48: 12,
        72: 12,
        96: 12,
        120: 12,
        144: 12,
    }


def test_build_candle_window_feature_returns_expected_dimension() -> None:
    start_time = datetime(2024, 1, 1, tzinfo=timezone.utc)
    candles = [
        Candle(
            open_time=start_time + timedelta(hours=index),
            close_time=start_time + timedelta(hours=index + 1),
            open=100 + index,
            high=102 + index,
            low=99 + index,
            close=101 + index,
            volume=1000 + index,
        )
        for index in range(12)
    ]

    feature = build_candle_window_feature(candles)

    assert feature.window_size == 12
    assert feature.dimension == embedding_dimension(12)
    assert feature.feature_version == FEATURE_VERSION
    assert len(feature.vector) == 48
    assert min(feature.vector[0::4]) == 0.0
    assert max(feature.vector[0::4]) == 1.0


def test_build_feature_point_window_feature_supports_image_extracted_shapes() -> None:
    points = [
        CandleFeaturePoint(
            price_level=index / 11,
            signed_body_ratio=0.5 if index % 2 == 0 else -0.25,
            upper_wick_ratio=0.1,
            lower_wick_ratio=0.2,
        )
        for index in range(12)
    ]

    feature = build_feature_point_window_feature(points, window_size=24)

    assert feature.window_size == 24
    assert feature.dimension == embedding_dimension(24)
    assert len(feature.vector) == 96
    assert min(feature.vector[0::4]) == 0.0
    assert max(feature.vector[0::4]) == 1.0
