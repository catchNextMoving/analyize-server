from math import sin
from pathlib import Path
from types import SimpleNamespace

import pytest

import app.chart_interpretation.image.periodic_candle_count as periodic_candle_count
import app.chart_interpretation.shape.shape_models as shape_models
import app.chart_interpretation.shape.shape_postprocessing as shape_postprocessing
from app.chart_interpretation.image import (
    candle_masks,
    image_candle_count,
    preprocessing,
)
from app.chart_interpretation.image.chart_region import (
    _price_volume_split_row,
    detect_chart_region,
)
from app.chart_interpretation.image.regular_candles import (
    detect_regular_candles,
    visible_monochrome_candle_lower_bound,
)
from app.chart_interpretation.metadata.models import ExtractedChartMetadata
from app.chart_interpretation.shape import chart_shape
from app.chart_interpretation.shape.chart_shape import ImageShapeExtractor
from app.contracts.search import DateRange
from app.shared.enums import CandleInterval

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")


@pytest.mark.parametrize(
    ("width", "count", "dark", "volume"),
    [
        (390, 144, True, False),
        (1040, 72, False, True),
        (1040, 72, True, True),
        (1040, 180, True, False),
    ],
)
def test_regular_sequence_recovers_candle_count_and_closes(width, count, dark, volume):
    image = np.full((420, width, 3), 24 if dark else 250, np.uint8)
    levels = [
        round(165 + 82 * sin(i * 0.3) + 32 * sin(i * 0.89)) for i in range(count + 1)
    ]
    pitch = (width - 78) / count
    half = max(1, int(pitch * 0.29))
    for i, (opening, closing) in enumerate(zip(levels, levels[1:], strict=False)):
        x = round(30 + (i + 0.5) * pitch)
        color = (128, 175, 33) if closing < opening else (77, 79, 223)
        top, bottom = sorted((opening, closing))
        cv2.line(image, (x, top - 9), (x, bottom + 8), color, 1)
        cv2.rectangle(image, (x - half, top), (x + half, bottom), color, -1)
        if volume: cv2.rectangle(image,(x-half,370-i%25),(x+half,394),color,-1)  # fmt: skip # noqa: E701
    if width < 400:
        _, compressed = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 72])
        image = cv2.imdecode(compressed, cv2.IMREAD_COLOR)
    sequence = detect_regular_candles(cv2, np, image)
    assert sequence and sequence.count == count
    errors = [
        abs(c.close - level)
        for c, level in zip(sequence.candles, levels[1:], strict=True)
        if c
    ]
    assert len(errors) >= count * 0.92
    assert np.quantile(errors, 0.9) <= 4
    # Request a long native tail grid. Only the matching visible lattice can supply it.
    png = cv2.imencode(".png", image)[1].tobytes()
    shape = ImageShapeExtractor().extract_shape_points(_metadata(), png, 180)
    assert len(shape.points) == (180 if count == 180 else 144)


@pytest.mark.parametrize("gap", [False, True])
def test_monochrome_candle_grid_recovers_pixel_jitter_and_rejects_a_missing_bar(gap):
    count = 49
    image = np.full((160, 416, 3), 245, np.uint8)
    ink = (38, 38, 38)
    centers = [14 + 8 * i + (1 if i % 2 else -1) for i in range(count)]
    levels = [round(80 + 29 * sin(i * 0.48)) for i in range(count + 1)]
    for i, x in enumerate(centers):
        if gap and i == count // 2: continue  # fmt: skip # noqa: E701
        opening, closing = levels[i : i + 2]
        top, bottom = sorted((opening, closing))
        cv2.line(image, (x, top - 5), (x, bottom + 5), ink, 1)
        fill = (245, 245, 245) if closing < opening else ink
        cv2.rectangle(image, (x - 2, top), (x + 2, bottom), fill, -1)
        cv2.rectangle(image, (x - 2, top), (x + 2, bottom), ink, 1)
    sequence = detect_regular_candles(cv2, np, image)
    if gap:
        assert sequence is None
    else:
        assert sequence and [c.x for c in sequence.candles] == centers
        assert (
            max(
                abs(c.close - y)
                for c, y in zip(sequence.candles, levels[1:], strict=True)
            )
            <= 2
        )


def test_measured_prefix_rejects_a_short_fallback_on_an_annotated_monochrome_chart(
    monkeypatch,
):
    image = np.full((200, 820, 3), 245, np.uint8)
    ink = (38, 38, 38)
    levels = [round(100 + 38 * sin(i * 0.28)) for i in range(97)]
    for i, (opening, closing) in enumerate(zip(levels, levels[1:], strict=False)):
        x = 12 + 8 * i
        top, bottom = sorted((opening, closing))
        cv2.line(image, (x, top - 6), (x, bottom + 6), ink, 1)
        fill = (245, 245, 245) if closing < opening else ink
        cv2.rectangle(image, (x - 2, top), (x + 2, bottom), fill, -1)
        cv2.rectangle(image, (x - 2, top), (x + 2, bottom), ink, 1)
    for y in (30, 60, 90, 120, 150):
        cv2.putText(image, str(y), (782, y), cv2.FONT_HERSHEY_SIMPLEX, 0.4, ink, 1)
    assert 60 < visible_monochrome_candle_lower_bound(cv2, np, image) < 96
    image_bytes = cv2.imencode(".png", image)[1].tobytes()
    monkeypatch.setattr(chart_shape, "resolve_candle_count_estimate", lambda *args: 24)
    extractor = ImageShapeExtractor()
    conflict = extractor.extract_shape_points(_metadata(), image_bytes, None)
    assert not conflict.quality.is_usable
    assert "longer than the image estimate" in conflict.warnings[0].message
    explicit = extractor.extract_shape_points(_metadata(), image_bytes, 24)
    assert explicit.quality.is_usable


@pytest.mark.parametrize("style", ["prices", "large_gap", "capped"])
def test_padded_prices_with_small_recurring_gaps(style):
    # Screen coordinates of 18 hourly QNTUSDT bars, including a doji.
    bars = [
        (323, 297, 328, 313),
        (308, 297, 323, 308),
        (303, 287, 308, 292),
        (287, 267, 297, 272),
        (272, 221, 277, 221),
        (221, 181, 242, 236),
        (236, 211, 236, 216),
        (216, 211, 257, 247),
        (247, 186, 252, 201),
        (201, 201, 262, 262),
        (262, 236, 272, 257),
        (252, 186, 252, 211),
        (206, 191, 216, 196),
        (196, 109, 216, 135),
        (135, 48, 155, 64),
        (59, 59, 109, 104),
        (104, 38, 120, 69),
        (64, 28, 69, 38),
    ]
    if style == "large_gap": bars[1] = (289, 287, 323, 308)  # fmt: skip # noqa: E701
    image = np.full((360, 1160, 3), 245, np.uint8)
    expected = []
    for index, (opening, high, low, close) in enumerate(bars):
        x = 61 + 14 * index
        color = (94, 145, 13) if close <= opening else (67, 52, 215)
        cv2.line(image, (x, high), (x, low), color)
        cv2.rectangle(
            image, (x - 4, min(opening, close)), (x + 4, max(opening, close)), color, -1
        )
        if style == "capped":
            for tip in (high, low): cv2.line(image, (x - 4, tip), (x + 4, tip), color)  # fmt: skip # noqa: E701
        expected.append((x, opening, high, low, close))
    sequence = detect_regular_candles(cv2, np, image)
    if style != "prices":
        assert sequence is None
        return
    assert sequence is not None
    assert [(c.x, c.open, c.high, c.low, c.close) for c in sequence.candles] == expected


def test_wickless_volume_histogram_has_no_regular_candles():
    image = np.full((180, 600, 3), 22, np.uint8)
    for i in range(96):
        x = 10 + 6 * i
        cv2.rectangle(
            image,
            (x, round(80 + 35 * sin(i * 0.8))),
            (x + 3, 160),
            (60, 160, 70) if i % 2 else (80, 70, 200),
            -1,
        )
    assert detect_regular_candles(cv2, np, image) is None


def test_wide_connected_candle_run_uses_right_edge_for_last_candle() -> None:
    center = preprocessing.edge_candle_run_center(
        311,
        829,
        typical_run_width=8,
        use_right_edge=True,
    )

    assert center == 829.0


def test_dominant_body_bounds_separates_thick_body_from_long_wick() -> None:
    mask = np.zeros((160, 20), dtype=np.uint8)
    mask[10:120, 8:13] = 255
    mask[90:120, 5:15] = 255
    fallback_ys, _ = np.where(mask > 0)

    body_top, body_bottom = candle_masks.dominant_body_bounds(
        np,
        mask,
        fallback_ys,
    )

    assert (body_top, body_bottom) == (90, 119)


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
    assert result.quality.chart_region_method == "regular_candles"
    assert result.quality.chart_region_confidence == pytest.approx(0.90)
    assert result.quality.chart_region_fallback_used is False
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


def test_image_shape_extractor_does_not_guess_window_when_count_is_unknown(
    monkeypatch,
) -> None:
    image = np.zeros((240, 480, 3), dtype=np.uint8)
    monkeypatch.setattr(
        chart_shape,
        "temporal_candle_count_estimate_from_metadata",
        lambda _metadata: None,
    )
    monkeypatch.setattr(
        chart_shape,
        "estimate_periodic_candle_count",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        chart_shape,
        "estimate_candle_count",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        chart_shape,
        "_extract_with_fallbacks",
        lambda *_args, **_kwargs: pytest.fail("shape extraction must not run"),
    )

    result = ImageShapeExtractor().extract_shape_points(
        metadata=_metadata(),
        image_bytes=_encode_jpeg(image),
        target_window_size=None,
    )

    assert result.points == []
    assert result.warnings[0].code == "image_candle_extraction_failed"


def test_image_shape_extractor_uses_daily_date_range_for_fixed_window_size() -> None:
    image = np.zeros((420, 760, 3), dtype=np.uint8)
    image[:] = (18, 18, 18)
    _draw_colored_candles(image, count=72)
    metadata = ExtractedChartMetadata(
        symbol=None,
        interval=CandleInterval.ONE_DAY,
        date_range=DateRange(
            start_time="2025-08-07T00:00:00+09:00",
            end_time="2026-08-06T00:00:00+09:00",
        ),
        warnings=[],
    )

    result = ImageShapeExtractor().extract_shape_points(
        metadata=metadata,
        image_bytes=_encode_jpeg(image),
        target_window_size=None,
    )

    assert len(result.points) == 144
    assert result.quality.candle_count_estimate is not None
    assert result.quality.candle_count_estimate >= 144


def test_image_shape_extractor_prefers_valid_candle_count_badge() -> None:
    image = np.zeros((420, 760, 3), dtype=np.uint8)
    image[:] = (18, 18, 18)
    _draw_colored_candles(image, count=72)
    metadata = ExtractedChartMetadata(
        symbol=None,
        interval=CandleInterval.ONE_DAY,
        date_range=DateRange(
            start_time="2025-08-07T00:00:00+09:00",
            end_time="2026-08-06T00:00:00+09:00",
        ),
        warnings=[],
        candle_count_hint=243,
    )

    result = ImageShapeExtractor().extract_shape_points(
        metadata=metadata,
        image_bytes=_encode_jpeg(image),
        target_window_size=None,
    )

    assert len(result.points) == 144
    assert result.quality.candle_count_estimate == 243


def test_candle_count_estimate_uses_larger_valid_detector() -> None:
    assert (
        image_candle_count.select_largest_candle_count_estimate((4, 41, 24, None)) == 41
    )


def test_candle_count_estimate_uses_x_profile_for_dense_connected_candles() -> None:
    image = np.zeros((420, 760, 3), dtype=np.uint8)
    image[:] = (18, 18, 18)
    _draw_colored_candles(image, count=48)

    assert image_candle_count.estimate_candle_count(cv2, np, image) in {47, 48}


def test_candle_count_preprocessing_reuses_probe_region(monkeypatch) -> None:
    image = np.zeros((420, 760, 3), dtype=np.uint8)
    image[:] = (18, 18, 18)
    _draw_colored_candles(image, count=48)
    monkeypatch.setattr(preprocessing, "detect_regular_candles", lambda *_: None)
    original = preprocessing.detect_chart_region
    region_calls = 0

    def detect_once(*args, **kwargs):
        nonlocal region_calls
        region_calls += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(preprocessing, "detect_chart_region", detect_once)
    shared = preprocessing.ImageCandlePreprocessing(cv2, np, image)

    preprocessing.estimate_visible_candle_x_range(
        cv2,
        np,
        image,
        preprocessing=shared,
    )
    image_candle_count.estimate_candle_count(
        cv2,
        np,
        image,
        preprocessing=shared,
    )

    assert region_calls == 1


def test_price_volume_split_uses_inactive_panel_gap() -> None:
    candle_mask = np.zeros((240, 200), dtype=np.uint8)
    candle_mask[20:130, 20:180:15] = 255
    candle_mask[170:220, 20:180:15] = 255

    split_row = _price_volume_split_row(np, candle_mask)

    assert split_row is not None
    assert 130 <= split_row < 145


def test_price_volume_split_keeps_a_steep_move_across_a_color_gap() -> None:
    mask = np.zeros((240, 200), dtype=np.uint8)
    mask[18:125, 110:195:6] = 255
    for i, x in enumerate(range(5, 105, 5)):
        mask[155 + i : 175 + 2 * i, x : x + 2] = 255
    assert _price_volume_split_row(np, mask) is None


def test_periodic_edge_profile_estimates_dense_candle_count() -> None:
    x_values = np.arange(561, dtype=float)
    profile = 100.0 + 60.0 * np.cos((2.0 * np.pi * x_values) / 2.25)

    count = periodic_candle_count.periodic_count_from_edge_profile(
        np,
        profile,
        visible_width=537.0,
        expected_count=243,
    )

    assert count is not None
    assert 235 <= count <= 245


def test_bounded_periodic_count_uses_component_count_as_lower_bound() -> None:
    x_values = np.arange(972, dtype=float)
    profile = 100.0 + 60.0 * np.cos((2.0 * np.pi * x_values) / 20.0)

    count = periodic_candle_count.bounded_periodic_count_from_edge_profile(
        np,
        profile,
        visible_width=875.0,
        minimum_count=30,
        maximum_count=60,
    )

    assert 43 <= count <= 46


def test_physical_candle_count_prefers_repeated_center_spacing() -> None:
    detection = SimpleNamespace(
        candle_mask=np.zeros((40, 829), dtype=np.uint8),
        crop_width=829,
    )
    for index, left in enumerate(range(0, 821, 20)):
        width = 6 if index % 2 == 0 else 7
        detection.candle_mask[5:20, left : left + width] = 255

    estimate = periodic_candle_count._physical_candle_count_estimate(
        np,
        detection,
        visible_width=829.0,
    )

    assert estimate is not None

    assert estimate.confidence >= 0.55
    assert 41 <= estimate.count <= 43


def test_sparse_body_runs_remain_low_confidence_width_fallback() -> None:
    detection = SimpleNamespace(
        candle_mask=np.zeros((40, 972), dtype=np.uint8),
        crop_width=972,
    )
    for left, width in ((0, 6), (20, 7), (40, 6), (60, 7)):
        detection.candle_mask[5:20, left : left + width] = 255

    estimate = periodic_candle_count._physical_candle_count_estimate(
        np,
        detection,
        visible_width=829.0,
    )

    assert estimate is not None

    assert estimate.confidence < 0.5
    assert estimate.count == 129


def test_paired_edge_count_converts_two_edges_per_candle() -> None:
    x_values = np.arange(972, dtype=float)
    profile = 100.0 + 60.0 * np.cos((2.0 * np.pi * x_values) / 2.66)

    count = periodic_candle_count.paired_edge_candle_count_from_edge_profile(
        np,
        profile,
        visible_width=829.0,
        expected_count=129,
    )

    assert count is not None
    assert 154 <= count <= 159


def test_candle_count_merge_preserves_dense_mobile_candles() -> None:
    assert (
        image_candle_count.merged_x_position_count(
            [10.0, 14.0, 18.0, 22.0], 1000, merge_gap_ratio=0.002
        )
        == 4
    )
    assert (
        image_candle_count.merged_x_position_count(
            [10.0, 11.0, 30.0, 31.0], 1000, merge_gap_ratio=0.002
        )
        == 2
    )


def test_legacy_color_polarity_detects_korean_blue_red_convention() -> None:
    hsv = np.zeros((4, 4, 3), dtype=np.uint8)
    hsv[:, :2] = (92, 180, 200)
    first_mask = np.zeros((4, 4), dtype=np.uint8)
    first_mask[:, :2] = 255

    hints = candle_masks.legacy_color_polarity_hints(np, hsv, first_mask)

    assert hints == {0: False, 1: True}


def test_bucket_prefers_dominant_vertical_candle_over_small_mixed_fragments() -> None:
    positioned_points = [
        shape_models.DetectedCandlePoint(
            x_position=0.0,
            point=shape_models.ImageShapePoint(
                price_level=0.1,
                signed_body_ratio=0.1,
                upper_wick_ratio=0.1,
                lower_wick_ratio=0.1,
                vertical_span=0.02,
            ),
        ),
        shape_models.DetectedCandlePoint(
            x_position=0.92,
            point=shape_models.ImageShapePoint(
                price_level=0.45,
                signed_body_ratio=-0.19,
                upper_wick_ratio=0.81,
                lower_wick_ratio=0.0,
                vertical_span=0.15,
            ),
        ),
        shape_models.DetectedCandlePoint(
            x_position=0.96,
            point=shape_models.ImageShapePoint(
                price_level=0.42,
                signed_body_ratio=0.5,
                upper_wick_ratio=0.0,
                lower_wick_ratio=0.5,
                vertical_span=0.015,
            ),
        ),
        shape_models.DetectedCandlePoint(
            x_position=1.0,
            point=shape_models.ImageShapePoint(
                price_level=0.42,
                signed_body_ratio=0.38,
                upper_wick_ratio=0.12,
                lower_wick_ratio=0.5,
                vertical_span=0.02,
            ),
        ),
    ]

    bucketed = shape_postprocessing.bucket_positioned_feature_points(
        positioned_points, target_window_size=2
    )

    assert bucketed[-1].signed_body_ratio < 0
    assert bucketed[-1].upper_wick_ratio > 0.7


def test_late_duplicate_lower_wick_body_is_smoothed_symmetrically() -> None:
    points = [
        shape_models.ImageShapePoint(0.50, 0.1, 0.1, 0.1, 0.04) for _ in range(10)
    ]
    points[5] = shape_models.ImageShapePoint(0.50, 0.1, 0.1, 0.8, 0.04)
    points[6] = shape_models.ImageShapePoint(0.30, -0.9, 0.1, 0.1, 0.04)
    points[7] = shape_models.ImageShapePoint(0.52, 0.1, 0.1, 0.75, 0.04)

    smoothed = shape_postprocessing._smooth_isolated_shape_noise(points)

    assert smoothed[6].price_level == pytest.approx(0.51)
    assert smoothed[6].signed_body_ratio == pytest.approx(0.1)


def test_bucket_preserves_major_vertical_candle_without_mixed_directions() -> None:
    points = [
        shape_models.ImageShapePoint(0.5, 0.1, 0.1, 0.1, 0.04),
        shape_models.ImageShapePoint(0.55, 0.15, 0.8, 0.05, 0.42),
        shape_models.ImageShapePoint(0.6, 0.2, 0.15, 0.1, 0.05),
    ]

    chosen = shape_postprocessing._choose_bucket_point(points, previous_point=None)

    assert chosen is points[1]


def test_image_shape_extractor_falls_back_to_monochrome_candles() -> None:
    image = np.full((420, 760, 3), 245, dtype=np.uint8)
    _draw_monochrome_candles(image, count=24)

    result = ImageShapeExtractor().extract_shape_points(
        metadata=_metadata(),
        image_bytes=_encode_jpeg(image),
        target_window_size=24,
    )

    assert len(result.points) == 24
    assert result.quality.chart_region_detected is False
    assert result.quality.chart_region_method == "layout_fallback"
    assert result.quality.chart_region_confidence == pytest.approx(0.55)
    assert result.quality.chart_region_fallback_used is True
    assert result.is_usable is True
    assert result.quality.quality_score >= 0.9


def test_mobile_stock_chart_keeps_low_left_edge_and_excludes_floating_controls() -> (
    None
):
    image = _draw_mobile_stock_chart()

    region = detect_chart_region(cv2, np, image, target_window_size=72)
    result = ImageShapeExtractor().extract_shape_points(
        metadata=_metadata(),
        image_bytes=_encode_jpeg(image),
        target_window_size=72,
    )

    assert region.method == "grid_price_panel"
    assert region.region.y_start <= 445
    assert region.region.y_end >= 1_005
    assert len(result.points) == 72
    assert result.points[0].price_level < 0.5
    assert np.mean([point.price_level for point in result.points[:8]]) < np.mean(
        [point.price_level for point in result.points[24:52]]
    )
    assert result.quality.body_detection_ratio >= 0.7


@pytest.mark.local_regression
@pytest.mark.parametrize("image_name", ["test4.jpg", "test6.jpg"])
def test_binance_price_region_excludes_volume_panel(image_name) -> None:
    image_path = Path("testImg") / image_name
    if not image_path.exists():
        pytest.skip(f"local chart regression image is not available: {image_path}")
    image = cv2.imread(str(image_path))

    region = detect_chart_region(cv2, np, image, target_window_size=48)

    assert region.method == "price_volume_split"
    assert region.region.y_end <= image.shape[0] * 0.65


@pytest.mark.local_regression
def test_test4_shape_preserves_breakout_after_volume_panel_split() -> None:
    image_path = Path("testImg/test4.jpg")
    if not image_path.exists():
        pytest.skip(f"local chart regression image is not available: {image_path}")

    result = ImageShapeExtractor().extract_shape_points(
        metadata=_metadata(),
        image_bytes=image_path.read_bytes(),
        target_window_size=None,
    )
    prices = np.array([point.price_level for point in result.points])

    assert result.quality.candle_count_estimate is not None
    assert result.quality.candle_count_estimate > 40
    assert len(prices) == 48
    assert np.mean(prices[24:28]) > np.mean(prices[8:22]) + 0.3
    assert np.mean(prices[-12:]) > np.mean(prices[:20]) + 0.35


@pytest.mark.local_regression
def test_test6_shape_preserves_rising_structure_without_volume_artifacts() -> None:
    image_path = Path("testImg/test6.jpg")
    if not image_path.exists():
        pytest.skip(f"local chart regression image is not available: {image_path}")

    result = ImageShapeExtractor().extract_shape_points(
        metadata=_metadata(),
        image_bytes=image_path.read_bytes(),
        target_window_size=None,
    )
    prices = np.array([point.price_level for point in result.points])

    assert result.quality.candle_count_estimate is not None
    assert 150 <= result.quality.candle_count_estimate <= 162
    assert len(prices) == 144
    assert np.corrcoef(np.arange(len(prices)), prices)[0, 1] > 0.85
    # Linear image-space levels retain the real late rally/pullback; the former
    # power curve compressed these moves and cannot define this bound anymore.
    assert np.max(np.abs(np.diff(prices))) < 0.25
    assert np.mean(prices[-18:]) > np.mean(prices[:30]) + 0.55
    image = cv2.imdecode(np.frombuffer(image_path.read_bytes(), np.uint8), 1)
    sequence = preprocessing.ImageCandlePreprocessing(cv2, np, image).candle_sequence()
    assert sequence is not None
    red_stem = min((c for c in sequence.candles if c), key=lambda c: abs(c.x - 690))
    # This JPEG stores the entire red stem at the same four-pixel width.
    # Preserve its observed bottom endpoint rather than inventing an internal
    # body boundary to satisfy the former >= 0.8 upper-wick assertion.
    assert red_stem.bullish is False
    assert 380 <= red_stem.close <= 410
    assert red_stem.high <= 90


@pytest.mark.local_regression
@pytest.mark.skipif(
    not Path("testImg/stock_test1.jpg").exists(),
    reason="local stock chart regression image is not available",
)
def test_local_stock_test1_starts_from_low_price_region() -> None:
    image_path = Path("testImg/stock_test1.jpg")
    image = cv2.imread(str(image_path))

    region = detect_chart_region(cv2, np, image, target_window_size=72)
    result = ImageShapeExtractor().extract_shape_points(
        metadata=_metadata(),
        image_bytes=image_path.read_bytes(),
        target_window_size=72,
    )

    assert region.region.y_end >= image.shape[0] * 0.70
    assert len(result.points) == 72
    assert max(point.price_level for point in result.points[:8]) < 0.5
    assert np.mean([point.price_level for point in result.points[:8]]) < np.mean(
        [point.price_level for point in result.points[20:55]]
    )


@pytest.mark.local_regression
@pytest.mark.skipif(
    not Path("testImg/stock_test1.jpg").exists(),
    reason="local stock chart regression image is not available",
)
def test_local_stock_test1_is_stable_after_analysis_jpeg_reencoding() -> None:
    image_path = Path("testImg/stock_test1.jpg")
    image = cv2.imread(str(image_path))
    original = ImageShapeExtractor().extract_shape_points(
        metadata=_metadata(),
        image_bytes=image_path.read_bytes(),
        target_window_size=72,
    )
    encoded, analysis_jpeg = cv2.imencode(
        ".jpg",
        image,
        [cv2.IMWRITE_JPEG_QUALITY, 95],
    )
    assert encoded

    reencoded = ImageShapeExtractor().extract_shape_points(
        metadata=_metadata(),
        image_bytes=analysis_jpeg.tobytes(),
        target_window_size=72,
    )

    original_prices = np.array([point.price_level for point in original.points])
    reencoded_prices = np.array([point.price_level for point in reencoded.points])
    assert len(reencoded_prices) == 72
    assert np.max(np.abs(original_prices - reencoded_prices)) < 0.2


@pytest.mark.local_regression
@pytest.mark.skipif(
    not Path("testImg/stock_test1.jpg").exists(),
    reason="local stock chart regression image is not available",
)
def test_local_stock_test1_144_points_has_no_wick_only_deep_dip() -> None:
    image = cv2.imread("testImg/stock_test1.jpg")
    encoded, analysis_jpeg = cv2.imencode(
        ".jpg",
        image,
        [cv2.IMWRITE_JPEG_QUALITY, 95],
    )
    assert encoded
    metadata = ExtractedChartMetadata(
        symbol=None,
        interval=CandleInterval.ONE_DAY,
        date_range=DateRange(
            start_time="2025-08-07T00:00:00+09:00",
            end_time="2026-08-06T00:00:00+09:00",
        ),
        warnings=[],
    )

    result = ImageShapeExtractor().extract_shape_points(
        metadata=metadata,
        image_bytes=analysis_jpeg.tobytes(),
        target_window_size=None,
    )
    prices = [point.price_level for point in result.points]
    isolated_dip_depths = [
        ((prices[index - 1] + prices[index + 1]) / 2) - prices[index]
        for index in range(1, len(prices) - 1)
        if prices[index] < prices[index - 1] and prices[index] < prices[index + 1]
    ]

    assert len(prices) == 144
    assert max(isolated_dip_depths) < 0.3
    assert prices[-1] > max(prices[-6:-1])


def test_bucket_price_outlier_requires_repeated_support() -> None:
    supported = [
        shape_models.ImageShapePoint(0.41, 0.1, 0.1, 0.1, 0.2),
        shape_models.ImageShapePoint(0.43, 0.1, 0.1, 0.1, 0.2),
    ]
    jpeg_ringing_outlier = shape_models.ImageShapePoint(0.03, 0.1, 0.1, 0.1, 0.5)

    filtered = shape_postprocessing.remove_isolated_bucket_price_outlier(
        [jpeg_ringing_outlier, *supported]
    )

    assert filtered == supported


def test_two_sample_bucket_rejects_wick_only_price_outlier() -> None:
    wick_only_outlier = shape_models.ImageShapePoint(0.03, 0.004, 0.5, 0.5, 0.41)
    body_supported = shape_models.ImageShapePoint(0.45, 1.0, 0.0, 0.0, 0.02)

    filtered = shape_postprocessing.remove_isolated_bucket_price_outlier(
        [wick_only_outlier, body_supported]
    )

    assert filtered == [body_supported]


def test_monochrome_floating_button_group_is_removed_without_erasing_candle() -> None:
    dark_mask = np.zeros((300, 300), dtype=np.uint8)
    candle_mask = np.zeros_like(dark_mask)
    for y in (50, 100, 150):
        cv2.rectangle(dark_mask, (20, y), (59, y + 39), 255, -1)
        cv2.rectangle(candle_mask, (20, y), (59, y + 39), 255, -1)
    cv2.line(candle_mask, (220, 80), (220, 230), 255, 2)

    cleaned = candle_masks.remove_floating_ui_components(
        cv2, np, candle_mask, dark_mask
    )

    assert cv2.countNonZero(cleaned[45:195, 15:65]) == 0
    assert cv2.countNonZero(cleaned[80:231, 218:223]) > 0


def test_right_axis_trim_keeps_last_candle_inside_plot() -> None:
    mask = np.zeros((160, 200), dtype=np.uint8)
    cv2.rectangle(mask, (190, 40), (193, 120), 255, -1)
    cv2.rectangle(mask, (198, 50), (199, 100), 255, -1)

    cleaned = candle_masks.remove_overlay_components(
        cv2,
        np,
        mask,
        target_window_size=72,
        trim_right_axis=True,
        min_area=2,
    )

    assert cv2.countNonZero(cleaned[:, 190:194]) > 0
    assert cv2.countNonZero(cleaned[:, 198:200]) == 0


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
        cv2.rectangle(
            image, (center_x - 4, body_top), (center_x + 4, body_bottom), color, -1
        )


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
        cv2.rectangle(
            image, (center_x - 4, body_top), (center_x + 4, body_bottom), color, -1
        )


def _draw_mobile_stock_chart():
    height, width = 1_404, 648
    image = np.full((height, width, 3), 252, dtype=np.uint8)
    plot_left, plot_right = 0, 560
    plot_top, plot_bottom = 443, 1_012

    cv2.rectangle(image, (0, 90), (220, 135), (30, 30, 220), -1)
    cv2.rectangle(image, (0, 335), (width - 1, 338), (205, 205, 205), -1)
    for x in (0, 88, 178, 268, 358, 448, 540):
        cv2.line(image, (x, plot_top), (x, plot_bottom), (210, 210, 210), 1)
    for y in (plot_top, 590, 765, 940, plot_bottom):
        cv2.line(image, (plot_left, y), (plot_right, y), (205, 205, 205), 1)

    legend_colors = ((70, 180, 70), (50, 50, 220), (210, 70, 180), (20, 170, 230))
    for index, color in enumerate(legend_colors):
        cv2.rectangle(
            image,
            (6 + index * 34, plot_top + 8),
            (15 + index * 34, plot_top + 18),
            color,
            -1,
        )

    for y in (602, 658, 714):
        cv2.rectangle(image, (16, y), (63, y + 47), (125, 125, 125), -1)
        cv2.circle(image, (39, y + 23), 10, (235, 235, 235), 2)

    prices: list[float] = []
    for index in range(72):
        if index < 18:
            price = 0.08 + (index / 18) * 0.58
        elif index < 38:
            price = 0.62 + ((index % 7) - 3) * 0.025
        elif index < 48:
            price = 0.72 + (index - 38) * 0.018
        else:
            price = 0.86 - ((index - 48) / 23) * 0.62
        prices.append(price)

    for index, price in enumerate(prices):
        center_x = 4 + int(index * ((plot_right - 12) / 71))
        center_y = plot_bottom - 18 - int(price * (plot_bottom - plot_top - 55))
        bullish = index == 0 or price >= prices[index - 1]
        color = (70, 190, 70) if bullish else (60, 60, 220)
        cv2.line(image, (center_x, center_y - 10), (center_x, center_y + 11), color, 1)
        cv2.rectangle(
            image, (center_x - 2, center_y - 4), (center_x + 2, center_y + 5), color, -1
        )

    cv2.line(image, (0, 1_065), (560, 1_065), (185, 185, 185), 2)
    for index in range(30):
        x = index * 18
        bar_height = 12 + (index % 8) * 5
        cv2.line(image, (x, 1_150), (x, 1_150 - bar_height), (60, 60, 220), 2)
    return image


def test_image_shape_extractor_structures_runtime_failures(caplog) -> None:
    def fail_extraction(**_kwargs):
        raise RuntimeError("private OpenCV details")

    extractor = ImageShapeExtractor(extraction_function=fail_extraction)

    result = extractor.extract_shape_points(
        metadata=_metadata(),
        image_bytes=b"image",
        target_window_size=24,
    )

    assert result.points == []
    assert result.warnings[0].code == "image_candle_extraction_failed"
    assert result.warnings[0].message == "image candle structure extraction failed"
    record = next(
        item
        for item in caplog.records
        if getattr(item, "failure_stage", None) == "image_shape_extraction"
    )
    assert record.error_type == "RuntimeError"
    assert "private OpenCV details" not in result.warnings[0].message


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
