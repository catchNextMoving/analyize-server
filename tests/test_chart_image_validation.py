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


@pytest.mark.parametrize("method", ["search", "extract_input_pattern"])
@pytest.mark.parametrize("visible_label", [None, "BTC/USDT", "1h"])
def test_visible_candles_with_incomplete_image_metadata_need_a_labeled_image(
    method, visible_label
):
    from app.chart_interpretation.metadata.chart_metadata_ocr import (
        LocalChartMetadataExtractor,
    )

    box = ((20, 12), (150, 12), (150, 38), (20, 38))
    records = [(box, visible_label, 1.0)] if visible_label else []
    service = build_analysis_service(
        metadata_extractor=LocalChartMetadataExtractor(
            ocr_engine=Mock(run=Mock(return_value=records))
        )
    )
    service.query_preparation.prepare = Mock(
        side_effect=AssertionError("unlabeled candle crop reached search")
    )
    request = AnalysisSearchRequest(
        request_id="unlabeled",
        symbol="BTCUSDT",
        interval="1h",
        search_options={"search_profile": "fixed_window"},
    )
    response = getattr(service, method)(
        request,
        image_bytes=encode_image(candle_image()),
        image_filename="BTCUSDT_1h.png",
    )
    assert response.status == SearchStatus.NEEDS_CLARIFICATION
    assert response.missing_fields == ["image"]
    assert response.warnings[0].code == "image_replacement_required"
    assert response.input_pattern is None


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
