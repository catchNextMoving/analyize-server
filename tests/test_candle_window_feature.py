from datetime import datetime, timedelta, timezone

from app.domain.models import FEATURE_VERSION, Candle, CandleFeaturePoint
from app.features.candle_window import (
    build_candle_window_feature,
    build_feature_point_window_feature,
    choose_window_size,
    embedding_dimension,
)


def test_choose_window_size_uses_nearest_supported_size() -> None:
    assert choose_window_size(37) == 48
    assert choose_window_size(82) == 96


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
