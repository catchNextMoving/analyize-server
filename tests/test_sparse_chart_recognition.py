"""Zoomed charts must survive overlays without admitting bars or date fragments."""

from pathlib import Path

import cv2
import numpy as np
import pytest
from image_support import encode_image

from app.application.bootstrap import build_analysis_service
from app.chart_interpretation.image.chart_image_validation import (
    ChartImageKind,
    LocalChartImageValidator,
)
from app.chart_interpretation.image.chart_region import detect_chart_region
from app.chart_interpretation.image.sparse_candles import detect_sparse_candle_sequence
from app.chart_interpretation.metadata.chart_metadata_ocr import (
    LocalChartMetadataExtractor,
)
from app.chart_interpretation.metadata.chart_metadata_types import OcrTextCandidate
from app.chart_interpretation.metadata.chart_time_axis import (
    infer_visible_date_range,
    visible_time_ticks,
)
from app.chart_interpretation.metadata.models import ExtractedChartMetadata
from app.chart_interpretation.shape.chart_shape import ImageShapeExtractor
from app.contracts.search import AnalysisSearchRequest
from app.shared.enums import CandleInterval


def sparse_chart(*, light=False, overlays=True, wicks=True, count=16, wick_offset=0):
    image = np.full((2340, 1080, 3), 240 if light else 32, np.uint8)
    levels = [
        1240,
        1160,
        1170,
        1215,
        1240,
        1205,
        1210,
        1175,
        1220,
        1225,
        1230,
        1175,
        955,
        1225,
        830,
        815,
    ]
    for i in range(count):
        x = 20 + i * 42
        opening = levels[i - 1] if i else 1270
        closing = levels[i]
        top, bottom = sorted((opening, closing))
        color = (135, 190, 35) if closing < opening else (75, 65, 245)
        if wicks:
            cv2.line(
                image,
                (x + wick_offset, top - 18),
                (x + wick_offset, bottom + 20),
                color,
                3,
            )
        cv2.rectangle(image, (x - 18, top), (x + 18, max(top + 3, bottom)), color, -1)
        cv2.rectangle(image, (x - 18, 1700 - (35 + i * 5)), (x + 18, 1700), color, -1)
    if overlays:
        cv2.line(image, (0, 842), (1000, 842), (75, 65, 245), 2)
        cv2.polylines(
            image,
            [np.array([(0, 1270), (400, 1220), (650, 1130)])],
            False,
            (200, 65, 190),
            3,
        )
        cv2.polylines(
            image,
            [np.array([(0, 1200), (400, 1180), (650, 930)])],
            False,
            (20, 185, 235),
            3,
        )
    return image


def sequence_for(image):
    region = detect_chart_region(cv2, np, image, 48).region
    y0, y1, x0, x1 = region.as_tuple()
    return detect_sparse_candle_sequence(cv2, np, image[y0:y1, x0:x1])


@pytest.mark.parametrize("light", [False, True])
@pytest.mark.parametrize("scale,quality", [(1.0, 95), (0.75, 80), (0.5, 70)])
def test_zoomed_doji_and_breakout_chart_survives_compression(light, scale, quality):
    image = cv2.resize(sparse_chart(light=light), None, fx=scale, fy=scale)
    _, encoded = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])
    content = encoded.tobytes()
    assert (
        LocalChartImageValidator().validate(content).kind == ChartImageKind.CANDLESTICK
    )
    sequence = sequence_for(cv2.imdecode(encoded, cv2.IMREAD_COLOR))
    assert sequence is not None
    assert 15 <= sequence.count <= 16
    result = ImageShapeExtractor().extract_shape_points(
        ExtractedChartMetadata(None, None, None, []), content, None
    )
    assert result.is_usable
    assert 15 <= result.quality.candle_count_estimate <= 16
    assert len(result.points) == 12
    prices = np.array([point.price_level for point in result.points])
    assert np.mean(prices[-3:]) > np.mean(prices[:8]) + 0.3


@pytest.mark.parametrize("overlays", [False, True])
def test_wide_rectangles_without_wicks_do_not_become_candles(overlays):
    image = sparse_chart(wicks=False, overlays=overlays)
    assert sequence_for(image) is None
    assert (
        LocalChartImageValidator().validate(encode_image(image)).kind
        == ChartImageKind.REPLACEMENT_REQUIRED
    )


@pytest.mark.parametrize("wick_offset", [0, 6])
def test_sparse_sequence_needs_centered_strokes_when_wicks_lose_color(wick_offset):
    panel = np.full((180, 400, 3), 35, np.uint8)
    for i in range(16):
        x, y = 15 + 20 * i, 125 - 5 * i
        color = (80, 180, 45) if i % 2 else (65, 70, 220)
        stem = x if i < 3 else x + wick_offset
        cv2.line(
            panel, (stem, y - 6), (stem, y + 20), color if i < 3 else (95, 95, 95), 1
        )
        cv2.rectangle(panel, (x - 8, y), (x + 8, y + 12), color, -1)
    sequence = detect_sparse_candle_sequence(cv2, np, panel)
    if wick_offset: assert sequence is None  # fmt: skip # noqa: E701
    else: assert sequence is not None and sequence.count == 16  # fmt: skip # noqa: E701


@pytest.mark.parametrize("light", [False, True])
@pytest.mark.parametrize("scale", [1.0, 0.51])
def test_grid_through_floating_bars_does_not_supply_missing_wicks(light, scale):
    panel = np.full((380, 600, 3), 230 if light else 30, np.uint8)
    grid = (155,) * 3 if light else (88,) * 3
    for i in range(18):
        x = 16 + 30 * i
        top = round(150 + 86 * np.sin(i / 3.2))
        bottom = top + 9 + i * 11 % 34
        color = (48, 183, 111) if i % 2 else (61, 68, 214)
        cv2.line(panel, (x, 0), (x, 378), grid, 1)
        if i in (1, 8, 15): cv2.line(panel, (x, top - 7), (x, bottom + 8), color, 2)  # fmt: skip # noqa: E701
        cv2.rectangle(panel, (x - 10, top), (x + 10, bottom), color, -1)
    small = cv2.resize(panel, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    _, jpeg = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 65])
    assert (
        LocalChartImageValidator().validate(jpeg.tobytes()).kind
        == ChartImageKind.REPLACEMENT_REQUIRED
    )


def test_few_wide_candles_do_not_bypass_evidence_minimum():
    image = sparse_chart(count=3)
    assert sequence_for(image) is None
    assert (
        LocalChartImageValidator().validate(encode_image(image)).kind
        == ChartImageKind.REPLACEMENT_REQUIRED
    )


def test_off_center_stems_do_not_supply_candle_evidence():
    image = sparse_chart(wick_offset=15, overlays=False)
    assert sequence_for(image) is None
    assert (
        LocalChartImageValidator().validate(encode_image(image)).kind
        == ChartImageKind.REPLACEMENT_REQUIRED
    )


@pytest.mark.parametrize(
    "bull,bear", [((210, 95, 30), (40, 150, 220)), ((170, 40, 210), (210, 190, 35))]
)
def test_sparse_candle_evidence_is_not_tied_to_one_exchange_palette(bull, bear):
    image = sparse_chart(overlays=False)
    image[np.all(image == (135, 190, 35), axis=2)] = bull
    image[np.all(image == (75, 65, 245), axis=2)] = bear
    assert (
        LocalChartImageValidator().validate(encode_image(image)).kind
        == ChartImageKind.CANDLESTICK
    )
    sequence = sequence_for(image)
    assert sequence is not None and sequence.count == 16


@pytest.mark.parametrize(
    "text", ["6-09-03 09:00", "026-09-03 09:00", "-09-03 09:00", "2026-02-30 09:00"]
)
def test_broken_date_is_not_reinterpreted_as_month_day(text):
    def candidate(label, x):
        return OcrTextCandidate(
            text=label,
            confidence=0.95,
            box=((x, 1500), (x + 180, 1500), (x + 180, 1520), (x, 1520)),
        )

    ticks = visible_time_ticks(
        [candidate(text, 0), candidate("2026-09-12 09:00", 330)], 2340, "Asia/Seoul"
    )
    assert [tick.raw_text for tick in ticks] == ["2026-09-12 09:00"]
    assert infer_visible_date_range(ticks, 1080, CandleInterval.ONE_DAY) is None


@pytest.mark.parametrize("method", ["extract_input_pattern", "search"])
def test_zoomed_chart_reaches_search_preparation(method):
    service = build_analysis_service()
    response = getattr(service, method)(
        AnalysisSearchRequest(
            request_id="sparse-chart", search_options={"search_profile": "fixed_window"}
        ),
        image_bytes=encode_image(sparse_chart()),
    )
    assert response.status in {"ok", "not_found"}
    assert response.input_pattern is not None
    assert not any(w.code == "image_replacement_required" for w in response.warnings)


@pytest.mark.local_regression
@pytest.mark.parametrize("scale,quality", [(1.0, 95), (0.75, 80), (0.5, 95), (0.5, 70)])
def test_brusdt_analysis_image_variants(scale, quality):
    path = Path("testImg/brusdt_daily.jpg")
    if not path.exists():
        pytest.skip("local BRUSDT regression image unavailable")
    image = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    image = cv2.resize(image, None, fx=scale, fy=scale)
    _, encoded = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])
    assert (
        LocalChartImageValidator().validate(encoded.tobytes()).kind
        == ChartImageKind.CANDLESTICK
    )
    result = ImageShapeExtractor().extract_shape_points(
        ExtractedChartMetadata(None, None, None, []), encoded.tobytes(), None
    )
    assert result.is_usable
    assert 15 <= result.quality.candle_count_estimate <= 16
    assert len(result.points) == 12


@pytest.mark.local_regression
def test_compressed_brusdt_retains_the_observed_breakout_and_reversal():
    import io

    from PIL import Image

    path = Path("testImg/brusdt_daily.jpg")
    if not path.exists(): pytest.skip("local BRUSDT regression image unavailable")  # fmt: skip # noqa: E701
    with Image.open(path) as image:
        resized = image.resize(
            tuple(round(v * 0.48) for v in image.size), Image.Resampling.LANCZOS
        )
    encoded = io.BytesIO()
    resized.save(encoded, format="JPEG", quality=60)
    raw = encoded.getvalue()
    assert LocalChartImageValidator().validate(raw).kind == ChartImageKind.CANDLESTICK
    result = ImageShapeExtractor().extract_shape_points(
        ExtractedChartMetadata(None, None, None, []), raw, None
    )
    assert result.quality.is_usable and result.quality.candle_count_estimate == 16
    # Closing body edges measured on the original screenshot, in screen order.
    closes = [
        549,
        454,
        466,
        514,
        547,
        504,
        510,
        465,
        516,
        526,
        537,
        466,
        240,
        531,
        115,
        100,
    ]
    expected = np.interp(np.linspace(0, 15, 12), np.arange(16), -np.array(closes))
    expected = (expected - expected.min()) / np.ptp(expected)
    assert np.max(np.abs([p.price_level for p in result.points] - expected)) < 0.06


@pytest.mark.local_regression
def test_brusdt_screenshot_admission_ocr_and_progressive_input():
    path = Path("testImg/brusdt_daily.jpg")
    if not path.exists():
        pytest.skip("local BRUSDT regression image unavailable")
    content = path.read_bytes()
    assert (
        LocalChartImageValidator().validate(content).kind == ChartImageKind.CANDLESTICK
    )
    extractor = LocalChartMetadataExtractor()
    metadata = extractor.extract(
        AnalysisSearchRequest(request_id="brusdt-metadata"), content
    )
    assert metadata.symbol == "BRUSDT"
    assert metadata.interval == CandleInterval.ONE_DAY
    assert metadata.date_range is None
    result = ImageShapeExtractor().extract_shape_points(metadata, content, None)
    assert result.is_usable
    assert result.quality.candle_count_estimate == 16
    assert len(result.points) == 12
    response = build_analysis_service(
        metadata_extractor=extractor
    ).extract_input_pattern(
        AnalysisSearchRequest(
            request_id="brusdt-input", search_options={"search_profile": "fixed_window"}
        ),
        image_bytes=content,
    )
    assert response.status == "ok"
    assert response.input_pattern is not None
    assert response.search_context is not None
    assert not any(w.code == "image_replacement_required" for w in response.warnings)
