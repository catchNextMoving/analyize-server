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
