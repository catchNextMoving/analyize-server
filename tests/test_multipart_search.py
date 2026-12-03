import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from idempotency_support import install_passthrough_idempotency
from image_support import CANDLE_PNG

from app.core.config import get_settings
from app.main import create_app

_VALID_PNG = CANDLE_PNG


@pytest.mark.parametrize(
    "endpoint", ["/api/v1/searches", "/api/v1/searches/input-pattern"]
)
@pytest.mark.parametrize("request_filename", [None, "request.json"])
@pytest.mark.parametrize(
    "invalid_fields, error_location",
    [
        (
            {
                "date_range": {
                    "start_time": "2024-01-02T00:00:00Z",
                    "end_time": "2024-01-01T00:00:00Z",
                }
            },
            ["date_range"],
        ),
        (
            {
                "date_range": {
                    "start_time": "2024-01-01T00:00:00",
                    "end_time": "2024-01-02T00:00:00Z",
                }
            },
            ["date_range", "start_time"],
        ),
        (
            {
                "search_options": {
                    "filters": {
                        "start_time_from": "2024-01-02T00:00:00Z",
                        "end_time_to": "2024-01-01T00:00:00Z",
                    }
                }
            },
            ["search_options", "filters"],
        ),
        (
            {
                "search_options": {
                    "rerank_weights": {
                        "price_shape": 0,
                        "candle_shape": 0,
                        "wick": 0,
                        "volume_pattern": 0,
                        "volatility": 0,
                    }
                }
            },
            ["search_options", "rerank_weights"],
        ),
        ({"search_options": {"top_k": 11}}, ["search_options", "top_k"]),
    ],
    ids=[
        "reversed-range",
        "naive-time",
        "reversed-filter",
        "zero-weights",
        "invalid-limit",
    ],
)
def test_multipart_validation_errors_are_json_serializable(
    monkeypatch,
    endpoint,
    request_filename,
    invalid_fields,
    error_location,
) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    monkeypatch.setenv("METADATA_EXTRACTOR_BACKEND", "heuristic")
    monkeypatch.setenv("SEARCH_INTENT_RESOLVER_BACKEND", "heuristic")
    get_settings.cache_clear()
    client = TestClient(create_app())
    payload = {
        "request_id": "req-validation",
        "prompt_text": "private-prompt",
        **invalid_fields,
    }

    response = client.post(
        endpoint,
        files={"request": (request_filename, json.dumps(payload), "application/json")},
    )

    assert response.status_code == 400
    detail = response.json()["detail"]
    assert detail["code"] == "invalid_request_json"
    assert detail["errors"][0]["loc"] == error_location
    assert detail["errors"][0]["msg"]
    assert all(
        "input" not in error and "ctx" not in error for error in detail["errors"]
    )
    assert "private-prompt" not in response.text


def test_multipart_search_extracts_metadata_from_filename(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.post(
        "/api/v1/searches",
        data={
            "request": (
                '{"request_id":"req-005",'
                '"search_options":{"search_profile":"fixed_window","top_k":10}}'
            )
        },
        files={
            "image": (
                "BTCUSDT_1h_2024-01-01_2024-01-03.png",
                _VALID_PNG,
                "image/png",
            )
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["query"]["symbol"] == "BTCUSDT"
    assert body["query"]["interval"] == "1h"


def test_multipart_search_accepts_json_request_part(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    request_json = json.dumps(
        {
            "request_id": "req-json-part",
            "search_options": {
                "search_profile": "fixed_window",
                "top_k": 10,
            },
        }
    )

    response = client.post(
        "/api/v1/searches",
        files={
            "request": ("request.json", request_json, "application/json"),
            "image": (
                "BTCUSDT_1h_2024-01-01_2024-01-03.png",
                _VALID_PNG,
                "image/png",
            ),
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["request_id"] == "req-json-part"
    assert body["query"]["symbol"] == "BTCUSDT"
    assert body["query"]["interval"] == "1h"


def test_multipart_input_pattern_endpoint_returns_progressive_contract(
    monkeypatch,
) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    app = create_app()
    install_passthrough_idempotency(app)
    client = TestClient(app)

    response = client.post(
        "/api/v1/searches/input-pattern",
        headers={"Idempotency-Key": "chart-search:req-input-pattern:input-pattern"},
        data={
            "request": (
                '{"request_id":"req-input-pattern",'
                '"source_chart":{"exchange":"BINANCE"},'
                '"search_options":{"search_profile":"fixed_window","top_k":10}}'
            )
        },
        files={
            "image": (
                "BTCUSDT_1h_2024-01-01_2024-01-03.png",
                _VALID_PNG,
                "image/png",
            )
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["request_id"] == "req-input-pattern"
    assert body["input_pattern"]["assetClass"] == "crypto"
    assert body["input_pattern"]["market"] == "BINANCE_USDT_FUTURES"
    assert body["input_pattern"]["symbol"] == "BTCUSDT"
    assert body["input_pattern"]["timeframe"] == "1h"
    assert body["input_pattern"]["instrumentType"] == "perpetual_future"
    assert body["input_pattern"]["productForm"] == "derivative"
    assert body["input_pattern"]["dataProvider"] == "binance"
    assert body["input_pattern"]["pointCount"] == 48
    assert body["input_pattern"]["extractionMethod"] == "database"
    assert body["input_pattern"]["points"][0] == {"x": 0, "y": 0.0}
    assert body["search_context"]["querySource"] == "db_ohlcv"
    assert body["search_context"]["assetClass"] == "crypto"
    assert body["search_context"]["instrumentType"] == "perpetual_future"
    assert body["search_context"]["productForm"] == "derivative"
    assert body["search_context"]["rangeStart"] == "2024-01-01T00:00:00Z"
    assert body["search_context"]["rangeEnd"] == "2024-01-03T00:00:00Z"
    assert body["search_context"]["windowSize"] == 48
    assert body["search_context"]["featureVersion"] == "chart-window-v1"
    assert len(body["search_context"]["featureVector"]) == 48 * 4


def test_multipart_search_compatibility_includes_progressive_snapshot(
    monkeypatch,
) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.post(
        "/api/v1/searches",
        data={
            "request": (
                '{"request_id":"req-progressive-compat",'
                '"source_chart":{"exchange":"BINANCE"},'
                '"search_options":{"search_profile":"fixed_window","top_k":10}}'
            )
        },
        files={
            "image": (
                "BTCUSDT_1h_2024-01-01_2024-01-03.png",
                _VALID_PNG,
                "image/png",
            )
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["input_pattern"]["symbol"] == "BTCUSDT"
    assert len(body["search_context"]["featureVector"]) == 48 * 4
    assert body["result_set"]["status"] == "succeeded"
    assert (
        body["result_set"]["results"][0]["chartTarget"]["listingId"]
        == "binance-perp-btcusdt"
    )


def test_multipart_search_accepts_standard_spring_style_multipart(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    monkeypatch.setenv("METADATA_EXTRACTOR_BACKEND", "heuristic")
    get_settings.cache_clear()
    client = TestClient(create_app())

    image_path = (
        Path(__file__).resolve().parents[2]
        / "backend"
        / "weasel"
        / "testsrc"
        / "testImg1-display-target100kb.jpg"
    )
    if not image_path.exists():
        pytest.skip(f"Spring E2E fixture image is not available: {image_path}")

    boundary = "spring-restclient-boundary"
    request_json = json.dumps(_spring_e2e_request(), separators=(",", ":"))
    body = _multipart_body(
        boundary=boundary,
        request_disposition='form-data; name="request"',
        request_json=request_json,
        image_disposition='form-data; name="image"; filename="testImg1-display-target100kb.jpg"',
        image_content_type="image/jpeg",
        image_bytes=image_path.read_bytes(),
    )

    response = client.post(
        "/api/v1/searches",
        content=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )

    assert response.status_code == 200
    assert response.json()["request_id"] == "100"


def test_multipart_search_rejects_nonstandard_extended_request_part_name(
    monkeypatch,
) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    monkeypatch.setenv("METADATA_EXTRACTOR_BACKEND", "heuristic")
    get_settings.cache_clear()
    client = TestClient(create_app())

    boundary = "raw-fallback-boundary"
    request_json = json.dumps(
        {
            "request_id": "req-raw-fallback",
            "search_options": {
                "search_profile": "fixed_window",
                "top_k": 10,
            },
        },
        separators=(",", ":"),
    )
    body = _multipart_body(
        boundary=boundary,
        request_disposition="form-data; name*=UTF-8''request",
        request_json=request_json,
        image_disposition='form-data; name="image"; filename="BTCUSDT_1h_2024-01-01_2024-01-03.png"',
        image_content_type="image/png",
        image_bytes=_VALID_PNG,
    )

    response = client.post(
        "/api/v1/searches",
        content=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )

    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "malformed_multipart"


def test_multipart_search_returns_400_when_request_part_is_missing(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.post(
        "/api/v1/searches",
        files={
            "image": (
                "BTCUSDT_1h_2024-01-01_2024-01-03.png",
                _VALID_PNG,
                "image/png",
            )
        },
    )

    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "missing_request_part"


def test_multipart_search_returns_400_when_request_json_is_invalid(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.post(
        "/api/v1/searches",
        data={"request": "{not-json"},
        files={
            "image": (
                "BTCUSDT_1h_2024-01-01_2024-01-03.png",
                _VALID_PNG,
                "image/png",
            )
        },
    )

    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "invalid_request_json"


def test_multipart_search_rejects_unsupported_image_signature(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.post(
        "/api/v1/searches",
        data={
            "request": (
                '{"request_id":"req-invalid-image",'
                '"search_options":{"search_profile":"fixed_window","top_k":10}}'
            )
        },
        files={
            "image": (
                "BTCUSDT_1h_2024-01-01_2024-01-03.png",
                b"not-a-real-image",
                "image/png",
            )
        },
    )

    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "UNSUPPORTED_IMAGE_FORMAT"


def test_multipart_search_rejects_image_content_type_mismatch(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.post(
        "/api/v1/searches",
        data={
            "request": (
                '{"request_id":"req-image-mime",'
                '"search_options":{"search_profile":"fixed_window","top_k":10}}'
            )
        },
        files={
            "image": (
                "BTCUSDT_1h_2024-01-01_2024-01-03.png",
                _VALID_PNG,
                "image/jpeg",
            )
        },
    )

    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "IMAGE_CONTENT_TYPE_MISMATCH"


def test_multipart_search_rejects_unknown_part(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.post(
        "/api/v1/searches",
        data={
            "request": (
                '{"request_id":"req-unknown-part",'
                '"search_options":{"search_profile":"fixed_window","top_k":10}}'
            ),
            "unexpected": "value",
        },
        files={"image": ("chart.png", _VALID_PNG, "image/png")},
    )

    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "unknown_multipart_part"


def test_multipart_search_rejects_duplicate_image_part(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.post(
        "/api/v1/searches",
        data={
            "request": (
                '{"request_id":"req-duplicate-image",'
                '"search_options":{"search_profile":"fixed_window","top_k":10}}'
            )
        },
        files=[
            ("image", ("first.png", _VALID_PNG, "image/png")),
            ("image", ("second.png", _VALID_PNG, "image/png")),
        ],
    )

    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "duplicate_image_part"


def _spring_e2e_request() -> dict:
    return {
        "request_id": "100",
        "thread_id": "10",
        "user_message_id": "20",
        "image_ref": "30",
        "prompt_text": None,
        "symbol": None,
        "interval": None,
        "date_range": None,
        "search_options": {
            "search_profile": "fixed_window",
            "distance_metric": "l2",
            "top_k": 20,
            "filters": {
                "market_types": [],
                "start_time_from": None,
                "end_time_to": None,
                "exclude_symbols": [],
                "min_avg_quote_volume": None,
                "min_max_quote_volume": None,
                "min_total_quote_volume": None,
                "min_volume_spike_ratio": None,
            },
            "rerank_weights": {
                "price_shape": 0.3,
                "candle_shape": 0.3,
                "wick": 0.2,
                "volume_pattern": 0.15,
                "volatility": 0.05,
            },
        },
    }


def _multipart_body(
    *,
    boundary: str,
    request_disposition: str,
    request_json: str,
    image_disposition: str,
    image_content_type: str,
    image_bytes: bytes,
) -> bytes:
    boundary_bytes = boundary.encode("ascii")
    return b"".join(
        [
            b"--",
            boundary_bytes,
            b"\r\n",
            f"Content-Disposition: {request_disposition}\r\n".encode("ascii"),
            b"Content-Type: application/json\r\n\r\n",
            request_json.encode("utf-8"),
            b"\r\n--",
            boundary_bytes,
            b"\r\n",
            f"Content-Disposition: {image_disposition}\r\n".encode("ascii"),
            f"Content-Type: {image_content_type}\r\n\r\n".encode("ascii"),
            image_bytes,
            b"\r\n--",
            boundary_bytes,
            b"--\r\n",
        ]
    )


def test_multipart_search_rejects_image_above_configured_limit(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    monkeypatch.setenv("SEARCH_MAX_IMAGE_BYTES", "16")
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.post(
        "/api/v1/searches",
        data={
            "request": (
                '{"request_id":"req-image-too-large",'
                '"search_options":{"search_profile":"fixed_window","top_k":10}}'
            )
        },
        files={
            "image": (
                "BTCUSDT_1h_2024-01-01_2024-01-03.png",
                b"x" * 17,
                "image/png",
            )
        },
    )

    assert response.status_code == 413
    assert response.json()["detail"]["code"] == "IMAGE_TOO_LARGE"
