import json
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from redis_idempotency_support import make_idempotency_store

from app.application.bootstrap import build_analysis_service
from app.contracts.search import AnalysisSearchRequest
from app.core.config import get_settings
from app.main import create_app
from app.similarity_search.adapters.memory import InMemoryCandidateSearchRepository
from app.similarity_search.engine_registry import (
    SearchEngineNotRegisteredError,
    SearchEngineRegistry,
    SearchEngineRuntime,
)
from app.similarity_search.ranking import RankingService


def test_contract_accepts_extensible_engine_ids_without_listing_experiments() -> None:
    request = AnalysisSearchRequest(
        request_id="registry-contract",
        search_pipeline_version="candidate.engine-3",
    )

    assert request.search_pipeline_version == "candidate.engine-3"


@pytest.mark.parametrize("engine_id", ["V2", "bad engine", "_hidden", ""])
def test_contract_rejects_invalid_engine_ids(engine_id: str) -> None:
    with pytest.raises(ValueError):
        AnalysisSearchRequest(
            request_id="registry-contract",
            search_pipeline_version=engine_id,
        )


def test_registry_has_only_explicitly_registered_runtimes() -> None:
    runtime = SearchEngineRuntime(
        InMemoryCandidateSearchRepository(),
        RankingService(),
    )
    registry = SearchEngineRegistry({"v1": runtime})

    assert registry.require("v1") is runtime
    with pytest.raises(SearchEngineNotRegisteredError):
        registry.require("v2")


@pytest.mark.parametrize(
    "endpoint",
    [
        "/api/v1/analysis/search",
        "/api/v1/searches",
        "/api/v1/searches/input-pattern",
        "/api/v1/searches/results",
    ],
)
def test_unknown_engine_returns_invalid_request_before_external_work(
    monkeypatch, endpoint
):
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    app = create_app()
    service = build_analysis_service()
    payload = {
        "request_id": "unknown-engine",
        "symbol": "BTCUSDT",
        "interval": "1h",
        "date_range": {
            "start_time": "2024-01-01T00:00:00Z",
            "end_time": "2024-01-03T00:00:00Z",
        },
        "search_options": {"search_profile": "fixed_window"},
    }
    if endpoint.endswith("/results"):
        checkpoint = service.extract_input_pattern(
            AnalysisSearchRequest.model_validate(payload)
        )
        payload = {
            "request_id": payload["request_id"],
            "input_pattern": checkpoint.input_pattern.model_dump(
                mode="json", by_alias=True
            ),
            "search_context": checkpoint.search_context.model_dump(
                mode="json", by_alias=True
            ),
            "search_options": checkpoint.effective_search_options.model_dump(
                mode="json"
            ),
        }
        payload["search_context"]["searchPipelineVersion"] = "unknown-engine"
    payload["search_pipeline_version"] = "unknown-engine"
    service.request_resolver = Mock(
        side_effect=AssertionError("must not resolve input")
    )
    service.query_preparation = Mock(
        side_effect=AssertionError("must not prepare query")
    )
    service.query_candle_loader = Mock(
        side_effect=AssertionError("must not load candles")
    )
    app.state.analysis_service = service
    store = make_idempotency_store()
    store.check_account_tier(payload["request_id"], "FREE", initialize=True)
    app.state.search_idempotency_store = store
    client = TestClient(app)
    stage = "results" if endpoint.endswith("/results") else "input-pattern"
    headers = {"Idempotency-Key": f"chart-search:{payload['request_id']}:{stage}"}

    if endpoint in {"/api/v1/analysis/search", "/api/v1/searches/results"}:
        response = client.post(endpoint, json=payload, headers=headers)
    else:
        response = client.post(
            endpoint,
            files={"request": (None, json.dumps(payload), "application/json")},
            headers=headers,
        )

    assert response.status_code == 200
    assert response.json()["status"] == "invalid_request"
    assert response.json().get("result_set") is None
    assert response.json()["warnings"][0]["code"] == "invalid_search_option"
    assert "unknown-engine" in response.json()["warnings"][0]["message"]
    service.request_resolver.resolve.assert_not_called()
    service.query_preparation.prepare.assert_not_called()
    service.query_candle_loader.load.assert_not_called()
