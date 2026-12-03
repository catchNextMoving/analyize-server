from pathlib import Path

import pytest

from app.candle_features.encoding import (
    build_feature_point_window_feature,
    resample_series,
)
from app.candle_features.models import CandleFeaturePoint
from app.chart_interpretation.image.candle_sequence import (
    attached_stem_bounds,
    detect_candle_sequence,
)
from app.chart_interpretation.image.chart_region import (
    ChartRegion,
    ChartRegionDetection,
)
from app.chart_interpretation.metadata.models import ExtractedChartMetadata
from app.chart_interpretation.shape.chart_shape import ImageShapeExtractor
from app.chart_interpretation.shape.shape_normalization import (
    normalize_feature_price_levels,
)
from app.chart_interpretation.shape.shape_sampling import extract_sequence_points
from app.query_preparation.projection import project_feature_input_pattern
from app.shared.enums import CandleInterval

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")


def test_image_price_normalization_preserves_linear_relative_height():
    points = [CandleFeaturePoint(p, 0.5, 0.25, 0.25) for p in (10, 11, 12, 14)]
    assert [p.price_level for p in normalize_feature_price_levels(points)] == [
        0,
        0.25,
        0.5,
        1,
    ]


def _chart(*, overlays=False):
    image = np.full((700, 850, 3), (40, 32, 26), dtype=np.uint8)
    closes = []
    for index in range(48):
        x = 22 + index * 14
        close = 610 - index * 3 - (300 if index >= 39 else 0)
        opening = close + (20 if index % 3 else -15)
        high, low = min(opening, close) - 7, max(opening, close) + 9
        if index == 26:
            high -= 80
        color = (150, 185, 35) if opening > close else (80, 55, 230)
        cv2.line(image, (x, high), (x, low), color, 2)
        cv2.rectangle(
            image, (x - 5, min(opening, close)), (x + 5, max(opening, close)), color, -1
        )
        closes.append(close)
    if overlays:
        cv2.rectangle(image, (180, 85), (280, 115), (80, 55, 230), 1)
        cv2.putText(
            image,
            "-175.52",
            (185, 108),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.5,
            (80, 55, 230),
            1,
        )
        for x in range(0, 850, 12):
            cv2.line(image, (x, 110), (x + 7, 110), (80, 55, 230), 2)
        cv2.line(image, (10, 640), (680, 280), (180, 60, 180), 2)
    return image, closes


@pytest.mark.parametrize("quality", [100, 95, 80])
@pytest.mark.parametrize("scale", [1.0, 0.75])
def test_lattice_and_prices_survive_jpeg_overlays_and_resize(quality, scale):
    image, closes = _chart(overlays=True)
    image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    _, payload = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])
    image = cv2.imdecode(payload, cv2.IMREAD_COLOR)
    sequence = detect_candle_sequence(cv2, np, image, (22 * scale, 680 * scale))
    assert sequence is not None
    assert sequence.count == 48
    assert abs(sequence.pitch - 14 * scale) < 0.15
    for i, candle in enumerate(sequence.candles):
        if candle is not None:
            assert candle.high <= candle.body_top <= candle.body_bottom <= candle.low
            assert abs(candle.close - closes[i] * scale) < image.shape[0] * 0.025
    assert sum(c is not None for c in sequence.candles) >= 42
    # The remote PnL label is not the high of a candle beneath it.
    assert all(c.high > 350 * scale for c in sequence.candles[12:19] if c is not None)


def test_real_wick_display_uses_measured_height_and_search_retains_close():
    image, _ = _chart()
    sequence = detect_candle_sequence(cv2, np, image, (22, 680))
    assert sequence is not None
    extracted = extract_sequence_points(
        sequence,
        ChartRegionDetection(ChartRegion(0, 700, 0, 850), 0.82, "colored_content"),
        48,
    )
    feature = build_feature_point_window_feature(extracted.points, window_size=48)
    display = project_feature_input_pattern(
        feature.vector, image_points=extracted.points
    )
    assert display[26] > feature.vector[26 * 4] + 0.1
    assert display[26] < 0.6  # A real wick in the low region is not the global high.
    assert max(display[39:]) == pytest.approx(1)


def test_attached_wick_does_not_cross_empty_space_to_a_label():
    stem = np.zeros(600, dtype=bool)
    stem[80:100] = True
    stem[470:535] = True
    assert attached_stem_bounds(stem, 490, 520) == (470, 534)


def test_long_missing_candle_run_is_not_confidently_interpolated():
    image, _ = _chart()
    image[:, 22 + 15 * 14 - 6 : 22 + 30 * 14 + 6] = (40, 32, 26)
    assert detect_candle_sequence(cv2, np, image, (22, 680)) is None


@pytest.mark.local_regression
@pytest.mark.parametrize("filename", ["qnt_1h.jpg", "nmr_1h.jpg"])
def test_local_phone_chart_is_stable_across_jpeg_encodings(filename):
    path = Path("testImg") / filename
    if not path.exists():
        pytest.skip(f"local chart fixture unavailable: {path}")
    original = path.read_bytes()
    image = cv2.imdecode(np.frombuffer(original, np.uint8), cv2.IMREAD_COLOR)
    variants = [original]
    for quality in (95, 85):
        _, payload = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])
        variants.append(payload.tobytes())
    meta = ExtractedChartMetadata(None, CandleInterval.ONE_HOUR, None, [])
    results = [
        ImageShapeExtractor().extract_shape_points(meta, data, None)
        for data in variants
    ]
    assert all(r.is_usable for r in results)
    counts = [r.quality.candle_count_estimate for r in results]
    assert max(counts) - min(counts) <= max(2, round(min(counts) * 0.035))
    assert len({len(r.points) for r in results}) == 1
    displays = []
    for result in results:
        feature = build_feature_point_window_feature(
            result.points, window_size=len(result.points)
        )
        display = project_feature_input_pattern(
            feature.vector, image_points=result.points
        )
        assert min(display[-6:]) > 0.45
        assert max(display[: len(display) // 2]) < 0.55
        displays.append(resample_series(display, 120))
    assert max(np.mean(np.abs(np.array(v) - displays[0])) for v in displays[1:]) < 0.07
