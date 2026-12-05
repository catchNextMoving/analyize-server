import pytest

from app.candle_features.models import CandleFeaturePoint
from app.market_data.adapters.memory_candles import build_fixture_candles
from app.query_preparation.assembly import (
    QueryFeatureAssembler,
    _aligned_image_tail_points,
)
from app.query_preparation.models import PreparedQuery, ResolvedQuerySource
from app.shared.enums import CandleInterval, QuerySourceType


def _point(price_level: float, *, body: float = 0.25) -> CandleFeaturePoint:
    return CandleFeaturePoint(
        price_level=price_level,
        signed_body_ratio=body,
        upper_wick_ratio=0.1,
        lower_wick_ratio=0.2,
        volume_ratio=0.5,
    )


def _hybrid_source(image_points: list[CandleFeaturePoint]) -> ResolvedQuerySource:
    return ResolvedQuerySource(
        source=QuerySourceType.DB_OHLCV_WITH_IMAGE_TAIL,
        candles=build_fixture_candles(
            symbol="BTCUSDT",
            interval=CandleInterval.ONE_HOUR,
            count=10,
        ),
        image_points=image_points,
        detected_candle_count=12,
        missing_tail_intervals=2,
        image_quality_score=0.8,
        warnings=[],
    )


def test_assemble_preserves_hybrid_tail_direction_and_candle_shape() -> None:
    source = _hybrid_source(
        [
            _point(0.5),
            _point(0.4, body=-0.3),
            _point(0.6, body=0.4),
        ]
    )
    original_image_points = list(source.image_points)

    prepared = QueryFeatureAssembler().assemble(source)

    assert isinstance(prepared, PreparedQuery)
    assert source.image_points == original_image_points
    price_levels = prepared.feature.vector[0::4]
    signed_bodies = prepared.feature.vector[1::4]
    assert price_levels[-2] < price_levels[-3] < price_levels[-1]
    assert signed_bodies[-2:] == (-0.3, 0.4)
    assert prepared.detected_candle_count == 12
    assert prepared.warnings[-1].code == "image_tail_patched"


@pytest.mark.parametrize("total", [18, 30, 54, 86, 180])
def test_hybrid_calibrates_breakout_from_shared_prefix_on_native_time_axis(total):
    base = [_point(4.0 + 0.001 * i) for i in range(total - 2)]
    # A final breakout extends beyond all known prices. Its magnitude must survive the join.
    size = min(total, 144)
    pixels = [_point(0.2 + 0.4 * i / (size - 1)) for i in range(size)]
    pixels[-1] = _point(0.9)
    result = _aligned_image_tail_points(
        db_points=base, image_points=pixels, missing_tail_intervals=2
    )
    expected = 4.0 + (0.9 - 0.2) * (total - 1) * 0.001 / 0.4
    assert result[-1].price_level == pytest.approx(expected, abs=0.001)
    assert result[-1].volume_ratio == 0.5


def test_assemble_anchors_flat_image_tail_to_db_join() -> None:
    prepared = QueryFeatureAssembler().assemble(
        _hybrid_source([_point(0.5), _point(0.5), _point(0.5)])
    )

    assert isinstance(prepared, PreparedQuery)
    price_levels = prepared.feature.vector[0::4]
    assert price_levels[-2:] == (price_levels[-3], price_levels[-3])
