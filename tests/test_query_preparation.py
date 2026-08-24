from app.domain.models import CandleFeaturePoint
from app.services.query_preparation import _aligned_image_tail_points


def _point(price_level: float, *, body: float = 0.25) -> CandleFeaturePoint:
    return CandleFeaturePoint(
        price_level=price_level,
        signed_body_ratio=body,
        upper_wick_ratio=0.1,
        lower_wick_ratio=0.2,
        volume_ratio=0.5,
    )


def test_image_tail_alignment_preserves_db_points_and_first_missing_move() -> None:
    db_points = [_point(10.0), _point(11.0), _point(12.0)]
    original_db_points = list(db_points)
    image_points = [
        _point(0.1),
        _point(0.2),
        _point(0.5),  # join predecessor
        _point(0.4, body=-0.3),
        _point(0.6, body=0.4),
    ]

    aligned = _aligned_image_tail_points(
        db_points=db_points,
        image_points=image_points,
        missing_tail_intervals=2,
    )

    assert db_points == original_db_points
    assert [point.price_level for point in aligned] == [11.6, 12.4]
    assert [point.signed_body_ratio for point in aligned] == [-0.3, 0.4]
    assert [point.upper_wick_ratio for point in aligned] == [0.1, 0.1]
    assert [point.lower_wick_ratio for point in aligned] == [0.2, 0.2]
    assert [point.volume_ratio for point in aligned] == [0.5, 0.5]


def test_image_tail_alignment_uses_db_join_for_flat_image_range() -> None:
    db_points = [_point(10.0), _point(12.0)]
    image_points = [_point(0.5), _point(0.5), _point(0.5)]

    aligned = _aligned_image_tail_points(
        db_points=db_points,
        image_points=image_points,
        missing_tail_intervals=2,
    )

    assert [point.price_level for point in aligned] == [12.0, 12.0]
