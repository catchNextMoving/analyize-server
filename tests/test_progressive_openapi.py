import pytest
from pydantic import ValidationError

from app.contracts.search import (
    AnalysisSearchResponse,
    InputPatternResponse,
    SearchResultsResponse,
)
from app.core.config import get_settings
from app.main import create_app


def test_progressive_endpoints_document_machine_readable_error_responses(
    monkeypatch,
) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    monkeypatch.delenv("SEARCH_IDEMPOTENCY_REDIS_HOST", raising=False)
    get_settings.cache_clear()
    schema = create_app().openapi()

    for path in ("/api/v1/searches/input-pattern", "/api/v1/searches/results"):
        responses = schema["paths"][path]["post"]["responses"]
        for status_code in ("400", "409", "503"):
            error_schema = responses[status_code]["content"]["application/json"][
                "schema"
            ]
            assert error_schema["$ref"].endswith("/ProgressiveErrorResponse")

    error_model = schema["components"]["schemas"]["ProgressiveErrorResponse"]
    assert error_model["properties"]["status"]["const"] == "error"
    assert error_model["required"] == ["error"]


def test_missing_fields_openapi_contract_uses_standard_codes(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    schema = create_app().openapi()

    missing_field_model = schema["components"]["schemas"]["MissingFieldCode"]
    assert missing_field_model["enum"] == [
        "symbol",
        "timeframe",
        "asset_class",
        "instrument_type",
        "product_form",
        "image",
    ]
    for response_model in (
        "AnalysisSearchResponse",
        "InputPatternResponse",
        "SearchResultsResponse",
    ):
        items = schema["components"]["schemas"][response_model]["properties"][
            "missing_fields"
        ]["items"]
        assert items["$ref"].endswith("/MissingFieldCode")


@pytest.mark.parametrize(
    "response_model",
    [AnalysisSearchResponse, InputPatternResponse, SearchResultsResponse],
)
def test_missing_fields_response_models_reject_legacy_codes(response_model) -> None:
    with pytest.raises(ValidationError):
        response_model(
            status="needs_clarification",
            request_id="req-legacy-missing-field",
            missing_fields=["interval"],
        )
