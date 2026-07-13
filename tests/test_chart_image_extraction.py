import pytest

from app.domain.enums import CandleInterval
from app.features.chart_image import ExtractedChartMetadata, ImageShapeExtractor
from app.features import chart_shape
from app.schemas.analysis import DateRange


cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")


def test_wide_connected_candle_run_uses_right_edge_for_last_candle() -> None:
    center = chart_shape._edge_candle_run_center(
        311,
        829,
        typical_run_width=8,
        use_right_edge=True,
    )

    assert center == 829.0


def test_image_shape_extractor_detects_colored_chart_region() -> None:
    image = np.zeros((420, 760, 3), dtype=np.uint8)
    image[:] = (18, 18, 18)
    _draw_colored_candles(image, count=24)

    result = ImageShapeExtractor().extract_shape_points(
        metadata=_metadata(),
        image_bytes=_encode_jpeg(image),
        target_window_size=24,
    )

    assert len(result.points) == 24
    assert result.quality.chart_region_detected is True
    assert result.quality.quality_score >= 0.9


def test_image_shape_extractor_auto_selects_nearest_supported_window() -> None:
    image = np.zeros((420, 760, 3), dtype=np.uint8)
    image[:] = (18, 18, 18)
    _draw_colored_candles(image, count=24)

    result = ImageShapeExtractor().extract_shape_points(
        metadata=_metadata(),
        image_bytes=_encode_jpeg(image),
        target_window_size=None,
    )

    assert len(result.points) == 24
    assert result.quality.candle_count_estimate in {23, 24}
    assert result.quality.chart_region_detected is True


def test_candle_count_estimate_uses_larger_valid_detector(monkeypatch) -> None:
    monkeypatch.setattr(chart_shape, "_estimate_colored_candle_count", lambda cv2, np, image: 4)
    monkeypatch.setattr(chart_shape, "_estimate_monochrome_candle_count", lambda cv2, np, image: 41)
    monkeypatch.setattr(chart_shape, "_estimate_x_profile_candle_count", lambda cv2, np, image: 24)

    assert chart_shape._estimate_candle_count(cv2, np, object()) == 41


def test_candle_count_estimate_uses_x_profile_for_dense_connected_candles() -> None:
    image = np.zeros((420, 760, 3), dtype=np.uint8)
    image[:] = (18, 18, 18)
    _draw_colored_candles(image, count=48)

    assert chart_shape._estimate_x_profile_candle_count(cv2, np, image) in {47, 48}
    assert chart_shape._estimate_candle_count(cv2, np, image) in {47, 48}


def test_candle_count_merge_preserves_dense_mobile_candles() -> None:
    assert chart_shape._merged_x_position_count([10.0, 14.0, 18.0, 22.0], 1000, merge_gap_ratio=0.002) == 4
    assert chart_shape._merged_x_position_count([10.0, 11.0, 30.0, 31.0], 1000, merge_gap_ratio=0.002) == 2


def test_bucket_prefers_dominant_vertical_candle_over_small_mixed_fragments() -> None:
    positioned_points = [
        chart_shape._DetectedCandlePoint(
            x_position=0.0,
            point=chart_shape._ImageShapePoint(
                price_level=0.1,
                signed_body_ratio=0.1,
                upper_wick_ratio=0.1,
                lower_wick_ratio=0.1,
                vertical_span=0.02,
            ),
        ),
        chart_shape._DetectedCandlePoint(
            x_position=0.92,
            point=chart_shape._ImageShapePoint(
                price_level=0.45,
                signed_body_ratio=-0.19,
                upper_wick_ratio=0.81,
                lower_wick_ratio=0.0,
                vertical_span=0.15,
            ),
        ),
        chart_shape._DetectedCandlePoint(
            x_position=0.96,
            point=chart_shape._ImageShapePoint(
                price_level=0.42,
                signed_body_ratio=0.5,
                upper_wick_ratio=0.0,
                lower_wick_ratio=0.5,
                vertical_span=0.015,
            ),
        ),
        chart_shape._DetectedCandlePoint(
            x_position=1.0,
            point=chart_shape._ImageShapePoint(
                price_level=0.42,
                signed_body_ratio=0.38,
                upper_wick_ratio=0.12,
                lower_wick_ratio=0.5,
                vertical_span=0.02,
            ),
        ),
    ]

    bucketed = chart_shape._bucket_positioned_feature_points(positioned_points, target_window_size=2)

    assert bucketed[-1].signed_body_ratio < 0
    assert bucketed[-1].upper_wick_ratio > 0.7


def test_image_shape_extractor_falls_back_to_monochrome_candles() -> None:
    image = np.full((420, 760, 3), 245, dtype=np.uint8)
    _draw_monochrome_candles(image, count=24)

    result = ImageShapeExtractor().extract_shape_points(
        metadata=_metadata(),
        image_bytes=_encode_jpeg(image),
        target_window_size=24,
    )

    assert len(result.points) == 24
    assert result.quality.chart_region_detected is True
    assert result.quality.quality_score >= 0.9


def _draw_colored_candles(image, count: int) -> None:
    height, width = image.shape[:2]
    x_start = int(width * 0.12)
    x_step = int(width * 0.72 / count)
    for index in range(count):
        center_x = x_start + index * x_step
        body_top = int(height * (0.62 - index * 0.006))
        body_bottom = body_top + 18 + index % 5
        wick_top = body_top - 16
        wick_bottom = body_bottom + 14
        color = (80, 210, 80) if index % 2 == 0 else (70, 70, 220)
        cv2.line(image, (center_x, wick_top), (center_x, wick_bottom), color, 2)
        cv2.rectangle(image, (center_x - 4, body_top), (center_x + 4, body_bottom), color, -1)


def _draw_monochrome_candles(image, count: int) -> None:
    height, width = image.shape[:2]
    x_start = int(width * 0.10)
    x_step = int(width * 0.78 / count)
    for index in range(count):
        center_x = x_start + index * x_step
        body_top = int(height * (0.58 - index * 0.004))
        body_bottom = body_top + 16 + index % 4
        wick_top = body_top - 14
        wick_bottom = body_bottom + 12
        color = (30, 30, 30)
        cv2.line(image, (center_x, wick_top), (center_x, wick_bottom), color, 2)
        cv2.rectangle(image, (center_x - 4, body_top), (center_x + 4, body_bottom), color, -1)


def _encode_jpeg(image) -> bytes:
    ok, buffer = cv2.imencode(".jpg", image)
    assert ok
    return buffer.tobytes()


def _metadata() -> ExtractedChartMetadata:
    return ExtractedChartMetadata(
        symbol="BTCUSDT",
        interval=CandleInterval.ONE_HOUR,
        date_range=DateRange(
            start_time="2024-01-01T00:00:00+00:00",
            end_time="2024-01-02T00:00:00+00:00",
        ),
        warnings=[],
    )
