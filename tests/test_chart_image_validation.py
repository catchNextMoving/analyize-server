from pathlib import Path
from unittest.mock import Mock

import cv2
import numpy as np
import pytest
from image_support import CANDLE_PNG, candle_image, encode_image

from app.application.bootstrap import build_analysis_service
from app.chart_interpretation.image.chart_image_validation import (
    ChartImageKind,
    LocalChartImageValidator,
)
from app.chart_interpretation.metadata.chart_metadata import ChartMetadataExtractor
from app.contracts.search import AnalysisSearchRequest
from app.shared.enums import SearchStatus


@pytest.mark.parametrize(
    "light,monochrome,hollow",
    [
        (False, False, False),
        (True, False, False),
        (True, True, False),
        (False, True, False),
        (True, True, True),
    ],
)
@pytest.mark.parametrize("extension", [".png", ".jpg"])
def test_recognizes_candle_structure_across_themes(
    light, monochrome, hollow, extension
):
    image = candle_image(light=light, monochrome=monochrome, hollow=hollow)
    assert (
        LocalChartImageValidator().validate(encode_image(image, extension)).kind
        == ChartImageKind.CANDLESTICK
    )


def test_compressed_price_panel_with_color_bleed_keeps_its_centered_wicks():
    import io

    from PIL import Image, ImageDraw

    rng = np.random.default_rng(53)
    image = Image.new("RGB", (1080, 2200), (30, 37, 47))
    draw = ImageDraw.Draw(image)
    price = 0.0
    bars = []
    for _ in range(48):
        close = price + rng.normal()
        low = min(price, close) - rng.uniform(0, 0.62)
        high = max(price, close) + rng.uniform(0, 0.62)
        bars.append((price, close, low, high))
        price = close
    minimum, spread = np.min(bars), np.ptp(bars)

    def y(value): return round(1450 - 690 * (value - minimum) / spread)  # fmt: skip

    for tick in range(740, 1451, 175): draw.line((0, tick, 1060, tick), fill=(50, 58, 70), width=2)  # fmt: skip # noqa: E701
    for index, (opening, closing, low, high) in enumerate(bars):
        x = 51 + 18 * index
        color = (41, 184, 129) if closing > opening else (242, 66, 91)
        draw.line((x, y(high), x, y(low)), fill=color, width=2)
        top, bottom = sorted((y(opening), y(closing)))
        draw.rectangle((x - 6, top, x + 6, max(top + 1, bottom)), fill=color)
        draw.rectangle(
            (x - 6, 1605 - round(rng.uniform(4, 78)), x + 6, 1605), fill=color
        )
    compressed = io.BytesIO()
    image.resize((659, 1342), Image.Resampling.LANCZOS).save(
        compressed, format="JPEG", quality=65
    )
    assert (
        LocalChartImageValidator().validate(compressed.getvalue()).kind
        == ChartImageKind.CANDLESTICK
    )


@pytest.mark.parametrize("extension", [".png", ".jpg"])
@pytest.mark.parametrize("show_bodies", [False, True])
def test_isolated_high_low_strokes_require_visible_candle_bodies(
    extension, show_bodies
):
    image = np.full((360, 1024, 3), 245, np.uint8)
    for i in range(72):
        x = 12 + 14 * i
        y = round(120 + 80 * np.sin(i / 7))
        color = (94, 145, 13) if i % 2 else (67, 52, 215)
        image[y : y + 70, x : x + 2] = color
        if show_bodies: image[y + 15 : y + 45, x - 3 : x + 5] = color  # fmt: skip # noqa: E701
    result = LocalChartImageValidator().validate(encode_image(image, extension)).kind
    expected = (
        ChartImageKind.CANDLESTICK
        if show_bodies
        else ChartImageKind.REPLACEMENT_REQUIRED
    )
    assert result == expected


def test_jpeg_halos_on_wickless_floating_bars_are_rejected():
    rng = np.random.default_rng(0)
    image = np.full((440, 800, 3), 25, np.uint8)
    for i in range(36):
        x = 45 + i * 20
        y = int(170 + 75 * np.sin(i / 6) + rng.uniform(-35, 35))
        color = (20, 150, 80) if i % 3 else (53, 60, 210)
        cv2.rectangle(
            image, (x - 5, y), (x + 5, y + int(rng.uniform(6, 50))), color, -1
        )
    _, encoded = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 65])
    assert (
        LocalChartImageValidator().validate(encoded.tobytes()).kind
        == ChartImageKind.REPLACEMENT_REQUIRED
    )


@pytest.mark.parametrize("kind", ["grid", "line", "candles_on_grid", "candles_on_line"])
@pytest.mark.parametrize("scale,quality", [(1, None), (0.8, 45), (1.3, 65)])
def test_candles_remain_distinct_from_grid_and_indicator_strokes(kind, scale, quality):
    image = np.full((300, 600, 3), 30, np.uint8)
    random = np.random.default_rng(17)
    colors = ((142, 189, 45), (75, 66, 235))

    def y(x): return int(140 + 100 * np.sin(x / 37) + 22 * np.sin(x / 12))  # fmt: skip

    for x in range(12, 591, 12):
        color = colors[random.integers(2)]
        if kind.endswith("grid"):
            cv2.line(image, (x, 20), (x, 280), color, 1)
            if x % 48 == 0: cv2.line(image, (0, x // 2), (599, x // 2), color, 1)  # fmt: skip # noqa: E701
        else: cv2.line(image, (x, y(x)), (x + 12, y(x + 12)), color, 2)  # fmt: skip # noqa: E701
    if kind.startswith("candles"):
        for i, x in enumerate(range(18, 580, 18)):
            level = 155 + int(72 * np.cos(x / 66))
            color = colors[i % 2]
            cv2.line(image, (x, level - 9), (x, level + 23), color, 2)
            cv2.rectangle(image, (x - 4, level), (x + 4, level + 12), color, -1)
    image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    encoded = (
        cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])[1].tobytes()
        if quality
        else encode_image(image)
    )
    result = LocalChartImageValidator().validate(encoded).kind
    expected = (
        ChartImageKind.CANDLESTICK
        if kind.startswith("candles")
        else ChartImageKind.REPLACEMENT_REQUIRED
    )
    assert result == expected


def test_uniform_image_and_tiny_crop_request_the_same_replacement():
    validator = LocalChartImageValidator()
    assert (
        validator.validate(encode_image(np.full((420, 760, 3), 128, np.uint8))).kind
        == ChartImageKind.REPLACEMENT_REQUIRED
    )
    assert (
        validator.validate(encode_image(np.zeros((12, 12, 3), np.uint8))).kind
        == ChartImageKind.REPLACEMENT_REQUIRED
    )


@pytest.mark.parametrize(
    "kind", ["text", "line", "bars", "noise", "few_candles", "blurred"]
)
def test_unrecognized_content_never_becomes_a_confirmed_chart(kind):
    image = np.full((420, 760, 3), 245, np.uint8)
    if kind == "text":
        for y in range(35, 410, 32):
            cv2.putText(
                image,
                "THIS IS A DOCUMENT 123456",
                (20, y),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.8,
                (25, 25, 25),
                2,
            )
    elif kind == "line":
        points = np.array([(x, 210 + int(90 * np.sin(x / 40))) for x in range(20, 740)])
        cv2.polylines(image, [points], False, (50, 180, 70), 3)
    elif kind == "bars":
        for i in range(24):
            cv2.rectangle(
                image,
                (30 + i * 28, 90 + (i % 5) * 30),
                (38 + i * 28, 390),
                (70, 70, 220) if i % 2 else (80, 210, 80),
                -1,
            )
    elif kind == "noise":
        image = np.random.default_rng(7).integers(0, 256, image.shape, dtype=np.uint8)
    elif kind == "few_candles":
        image = candle_image(count=3)
    else:
        image = cv2.GaussianBlur(candle_image(), (61, 61), 15)
    assert (
        LocalChartImageValidator().validate(encode_image(image)).kind
        == ChartImageKind.REPLACEMENT_REQUIRED
    )


def test_decode_and_runtime_failures_are_not_negative_classification(
    monkeypatch, caplog
):
    validator = LocalChartImageValidator()
    assert validator.validate(b"not an image").kind == ChartImageKind.UNREADABLE
    monkeypatch.setattr(
        validator, "_classify", Mock(side_effect=RuntimeError("private input"))
    )
    assert validator.validate(CANDLE_PNG).kind == ChartImageKind.FAILED
    assert "private input" not in caplog.text


@pytest.mark.parametrize("method", ["search", "extract_input_pattern"])
@pytest.mark.parametrize(
    "content,expected,code",
    [
        (
            encode_image(np.zeros((420, 760, 3), np.uint8)),
            SearchStatus.NEEDS_CLARIFICATION,
            "image_replacement_required",
        ),
        (
            encode_image(candle_image(count=3)),
            SearchStatus.NEEDS_CLARIFICATION,
            "image_replacement_required",
        ),
        (
            b"invalid image",
            SearchStatus.NEEDS_CLARIFICATION,
            "image_candle_extraction_failed",
        ),
    ],
)
def test_image_validation_precedes_metadata_and_db_even_with_complete_hints(
    method, content, expected, code
):
    metadata = Mock(spec=ChartMetadataExtractor)
    service = build_analysis_service(metadata_extractor=metadata)
    request = AnalysisSearchRequest.model_validate(
        {
            "request_id": "image-validation",
            "symbol": "BTCUSDT",
            "interval": "1h",
            "date_range": {
                "start_time": "2024-01-01T00:00:00Z",
                "end_time": "2024-01-03T00:00:00Z",
            },
        }
    )
    service.query_preparation.prepare = Mock(
        side_effect=AssertionError("DB must not be used")
    )
    response = getattr(service, method)(
        request,
        image_bytes=content,
        image_filename="BTCUSDT_1h_2024-01-01_2024-01-03.png",
    )
    assert response.status == expected
    assert response.warnings[0].code == code
    assert response.missing_fields == ["image"]
    assert response.input_pattern is None
    assert response.search_context is None
    metadata.extract.assert_not_called()


@pytest.mark.local_regression
@pytest.mark.parametrize(
    "filename",
    [
        "stock_test1.jpg",
        "test4.jpg",
        "test5.jpg",
        "test6.jpg",
        "testImg1.jpg",
        "testImg100kb.jpg",
        "testImg2.png",
        "testImg200kb.jpg",
        "testImg3.jpg",
        "testImg7.jpg",
    ],
)
def test_real_chart_admission(filename):
    path = Path(__file__).resolve().parents[1] / "testImg" / filename
    if not path.exists():
        pytest.skip("local chart image unavailable")
    assert (
        LocalChartImageValidator().validate(path.read_bytes()).kind
        == ChartImageKind.CANDLESTICK
    )


def test_nearly_uniform_image_requests_replacement_and_empty_file_is_unreadable():
    image = np.full((420, 760, 3), 128, np.uint8)
    image[150:250, 300:303] = 129
    validator = LocalChartImageValidator()
    assert (
        validator.validate(encode_image(image)).kind
        == ChartImageKind.REPLACEMENT_REQUIRED
    )
    assert validator.validate(b"").kind == ChartImageKind.UNREADABLE


@pytest.mark.parametrize("method", ["search", "extract_input_pattern"])
def test_validator_runtime_failure_is_retryable_and_stops_metadata(method):
    from app.chart_interpretation.image.chart_image_validation import (
        ChartImageValidation,
    )

    validator = Mock(spec=LocalChartImageValidator)
    validator.validate.return_value = ChartImageValidation(ChartImageKind.FAILED)
    metadata = Mock(spec=ChartMetadataExtractor)
    service = build_analysis_service(
        metadata_extractor=metadata, image_validator=validator
    )
    response = getattr(service, method)(
        AnalysisSearchRequest(request_id="validation-failed"), image_bytes=CANDLE_PNG
    )
    assert response.status == "failed"
    assert response.warnings[0].code == "image_validation_failed"
    assert response.missing_fields == []
    metadata.extract.assert_not_called()


@pytest.mark.parametrize(
    "endpoint", ["/api/v1/searches", "/api/v1/searches/input-pattern"]
)
@pytest.mark.parametrize(
    "content,status,code",
    [
        (
            encode_image(np.zeros((420, 760, 3), np.uint8)),
            "needs_clarification",
            "image_replacement_required",
        ),
        (
            encode_image(candle_image(count=3)),
            "needs_clarification",
            "image_replacement_required",
        ),
    ],
)
def test_http_image_rejection_contract_without_external_ai(
    monkeypatch, endpoint, content, status, code
):
    import json

    from fastapi.testclient import TestClient
    from idempotency_support import install_passthrough_idempotency

    from app.adapters.openai_client import OpenAIClient
    from app.core.config import get_settings
    from app.main import create_app

    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    monkeypatch.setenv("METADATA_EXTRACTOR_BACKEND", "local_ocr")
    monkeypatch.setenv("SEARCH_INTENT_RESOLVER_BACKEND", "heuristic")
    provider = Mock(side_effect=AssertionError("External AI is forbidden"))
    monkeypatch.setattr(OpenAIClient, "create_response", provider)
    get_settings.cache_clear()
    try:
        app = create_app()
        install_passthrough_idempotency(app)
        with TestClient(app) as client:
            response = client.post(
                endpoint,
                headers={"Idempotency-Key": "chart-search:invalid-image:input-pattern"},
                data={"request": json.dumps({"request_id": "invalid-image"})},
                files={
                    "image": (
                        "BTCUSDT_1h_2024-01-01_2024-01-03.png",
                        content,
                        "image/png",
                    )
                },
            )
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == status
        assert body["warnings"][0]["code"] == code
        assert body["missing_fields"] == ["image"]
        assert body["input_pattern"] is None
        assert body["search_context"] is None
        provider.assert_not_called()
    finally:
        get_settings.cache_clear()
