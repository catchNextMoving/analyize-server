import pytest

from app.candle_features.models import CandleFeaturePoint
from app.chart_interpretation.shape.shape_models import ImageShapePoint
from app.chart_interpretation.shape.shape_normalization import (
    normalize_feature_price_levels,
)
from app.chart_interpretation.shape.shape_postprocessing import (
    normalize_shape_price_levels,
)


def test_primary_and_fallback_shape_paths_share_price_normalization() -> None:
    price_levels = [0.1, 0.5, 0.9]
    feature_points = [
        CandleFeaturePoint(
            price_level=price,
            signed_body_ratio=0.2,
            upper_wick_ratio=0.1,
            lower_wick_ratio=0.1,
        )
        for price in price_levels
    ]
    shape_points = [
        ImageShapePoint(
            price_level=price,
            signed_body_ratio=0.2,
            upper_wick_ratio=0.1,
            lower_wick_ratio=0.1,
        )
        for price in price_levels
    ]

    normalized_features = normalize_feature_price_levels(feature_points)
    normalized_shapes = normalize_shape_price_levels(shape_points)

    assert [point.price_level for point in normalized_features] == pytest.approx(
        [point.price_level for point in normalized_shapes]
    )
