import json
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from idempotency_support import install_passthrough_idempotency
from image_support import CANDLE_PNG

from app.adapters.openai_client import OpenAIClient
from app.application.bootstrap import build_analysis_service
from app.contracts.search import AnalysisSearchRequest, SearchResultsRequest
from app.core.config import get_settings
from app.main import create_app
from app.search_intent.resolution import FREE_SEARCH_INTENT_MESSAGE
from app.shared.enums import DistanceMetric


def _request(prompt):
    return AnalysisSearchRequest.model_validate(
        {
            "request_id": "intent-flow",
            "prompt_text": prompt,
            "symbol": "BTCUSDT",
            "interval": "1h",
            "date_range": {
                "start_time": "2024-01-01T00:00:00Z",
                "end_time": "2024-01-03T00:00:00Z",
            },
            "search_options": {"search_profile": "fixed_window", "top_k": 10},
        }
    )


def _assert_warning(response):
    warnings = [
        warning
        for warning in response.warnings
        if warning.code == "account_tier_restricted"
    ]
    assert len(warnings) == 1
    assert warnings[0].message == FREE_SEARCH_INTENT_MESSAGE


@pytest.mark.parametrize(
    "endpoint",
    [
        "/api/v1/analysis/search",
        "/api/v1/searches",
        "/api/v1/searches/input-pattern",
    ],
)
def test_unsupported_intent_is_reported_without_blocking_normal_search(
    monkeypatch, endpoint
):
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    monkeypatch.setenv("METADATA_EXTRACTOR_BACKEND", "local_ocr")
    monkeypatch.setenv("SEARCH_INTENT_RESOLVER_BACKEND", "heuristic")
    provider = Mock(side_effect=AssertionError("External AI is forbidden"))
    monkeypatch.setattr(OpenAIClient, "create_response", provider)
    get_settings.cache_clear()
    request = _request(
        "BTCUSDT 1h, 마지막 캔들의 RSI가 30 아래이고 거래량은 평균의 5배인 조건"
    )
    try:
        app = create_app()
        install_passthrough_idempotency(app)
        with TestClient(app) as client:
            if endpoint.endswith("/analysis/search"):
                response = client.post(endpoint, json=request.model_dump(mode="json"))
            else:
                response = client.post(
                    endpoint,
                    headers={
                        "Idempotency-Key": "chart-search:intent-flow:input-pattern"
                    },
                    data={"request": request.model_dump_json()},
                    files={"image": ("chart.png", CANDLE_PNG, "image/png")},
                )
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "ok"
        warnings = [
            warning
            for warning in body["warnings"]
            if warning["code"] == "account_tier_restricted"
        ]
        assert warnings == [
            {
                "code": "account_tier_restricted",
                "message": FREE_SEARCH_INTENT_MESSAGE,
            }
        ]
        options = body.get("effective_search_options") or body["search_options"]
        assert options["filters"] == request.search_options.filters.model_dump(
            mode="json"
        )
        assert options[
            "rerank_weights"
        ] == request.search_options.rerank_weights.model_dump(mode="json")
        provider.assert_not_called()
    finally:
        get_settings.cache_clear()


def test_input_warning_does_not_change_effective_options_or_checkpoint():
    baseline = _request("BTCUSDT 1h")
    unsupported = _request("BTCUSDT 1h RSI가 30 아래이고 마지막에 거래량이 터지는 조건")
    service = build_analysis_service()
    expected = service.extract_input_pattern(baseline, image_bytes=CANDLE_PNG)
    actual = service.extract_input_pattern(unsupported, image_bytes=CANDLE_PNG)
    assert actual.status == expected.status == "ok"
    _assert_warning(actual)
    assert actual.effective_search_options == expected.effective_search_options
    assert (
        actual.effective_search_options_hash == expected.effective_search_options_hash
    )
    assert actual.search_context == expected.search_context
    assert actual.input_pattern == expected.input_pattern

    # Spring retains input-stage warnings; /results consumes only the checkpoint.
    result_request = SearchResultsRequest.model_validate(
        {
            "request_id": actual.request_id,
            "input_pattern": json.loads(
                actual.input_pattern.model_dump_json(by_alias=True)
            ),
            "search_context": json.loads(
                actual.search_context.model_dump_json(by_alias=True)
            ),
            "search_options": actual.effective_search_options.model_dump(mode="json"),
        }
    )
    result = build_analysis_service().search_results(result_request)
    assert result.status == "ok"
    assert result.result_set.result_count == 10


@pytest.mark.parametrize("method", ["search", "extract_input_pattern"])
def test_unsupported_warning_survives_missing_metadata(method):
    request = AnalysisSearchRequest(request_id="missing", prompt_text="RSI가 30 이하")
    response = getattr(build_analysis_service(), method)(request)
    assert response.status == "needs_clarification"
    _assert_warning(response)


@pytest.mark.parametrize("method", ["search", "extract_input_pattern"])
def test_unsupported_warning_survives_invalid_search_options(method):
    request = _request("RSI가 30 이하")
    request.search_options.distance_metric = DistanceMetric.COSINE
    response = getattr(build_analysis_service(), method)(request)
    assert response.status == "invalid_request"
    _assert_warning(response)


@pytest.mark.parametrize("method", ["search", "extract_input_pattern"])
def test_unsupported_warning_survives_market_data_failure(method):
    from app.market_data.ports import MarketDataRepository
    from app.shared.external_io import RepositoryError

    market_data = Mock(spec=MarketDataRepository)
    market_data.get_candles.side_effect = RepositoryError("private database failure")
    service = build_analysis_service(market_data=market_data)
    response = getattr(service, method)(_request("RSI가 30 이하"))
    assert response.status == "failed"
    _assert_warning(response)
    assert any(
        warning.code == "market_data_lookup_failed" for warning in response.warnings
    )
