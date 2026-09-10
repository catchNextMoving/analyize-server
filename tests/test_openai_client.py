from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.adapters.openai_client import OpenAIClient
from app.application.bootstrap import create_analysis_service
from app.chart_interpretation.adapters.openai_metadata import (
    OpenAIChartMetadataExtractor,
)
from app.chart_interpretation.metadata.models import ExtractedChartMetadata
from app.contracts.search import AnalysisSearchRequest
from app.core.config import Settings
from app.core.deadline import search_operation_deadline
from app.search_intent.adapters.openai_search_intent import OpenAISearchIntentResolver
from app.shared.external_io import ProviderTimeout


class FakeResponses:
    def __init__(self, response=None, error: Exception | None = None) -> None:
        self.response = response or SimpleNamespace(output_text="{}")
        self.error = error
        self.calls = 0

    def create(self, **_kwargs):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.response


class FakeSDKClient:
    def __init__(self, responses: FakeResponses) -> None:
        self.responses = responses
        self.timeouts = []
        self.closed = False

    def with_options(self, *, timeout):
        self.timeouts.append(timeout)
        return self

    def close(self) -> None:
        self.closed = True


def test_openai_client_reuses_sdk_client_and_closes_pool() -> None:
    responses = FakeResponses()
    sdk_client = FakeSDKClient(responses)
    factory_calls = []

    def factory(**kwargs):
        factory_calls.append(kwargs)
        return sdk_client

    client = OpenAIClient("secret", 20, client_factory=factory)

    client.create_response(timeout_seconds=10, model="test")
    client.create_response(timeout_seconds=10, model="test")
    client.close()

    assert factory_calls == [{"api_key": "secret", "timeout": 20}]
    assert responses.calls == 2
    assert sdk_client.closed is True


def test_openai_client_uses_remaining_search_deadline() -> None:
    sdk_client = FakeSDKClient(FakeResponses())
    client = OpenAIClient("secret", 20, client_factory=lambda **_kwargs: sdk_client)

    with search_operation_deadline(2):
        client.create_response(timeout_seconds=20, model="test")

    assert 0 < sdk_client.timeouts[0] <= 2


def test_openai_client_translates_timeout_but_not_programming_error() -> None:
    timeout_client = OpenAIClient(
        "secret",
        20,
        client_factory=lambda **_kwargs: FakeSDKClient(
            FakeResponses(error=TimeoutError("provider timeout"))
        ),
    )
    with pytest.raises(ProviderTimeout):
        timeout_client.create_response(timeout_seconds=20, model="test")

    bug_client = OpenAIClient(
        "secret",
        20,
        client_factory=lambda **_kwargs: FakeSDKClient(
            FakeResponses(error=RuntimeError("programming bug"))
        ),
    )
    with pytest.raises(RuntimeError, match="programming bug"):
        bug_client.create_response(timeout_seconds=20, model="test")


def test_metadata_provider_timeout_falls_back_but_programming_error_propagates() -> (
    None
):
    class TimeoutExtractor(OpenAIChartMetadataExtractor):
        def _request_metadata(self, image_bytes, image_filename):
            raise ProviderTimeout("provider timeout")

    class BrokenExtractor(OpenAIChartMetadataExtractor):
        def _request_metadata(self, image_bytes, image_filename):
            raise RuntimeError("programming bug")

    request = AnalysisSearchRequest.model_validate(
        {"account_tier": "PAID", "request_id": "req-openai-metadata"}
    )
    fallback = TimeoutExtractor(api_key="test", model="test").extract(
        request,
        image_bytes=b"image",
    )

    assert fallback.warnings[-1].code == "metadata_extraction_failed"
    with pytest.raises(RuntimeError, match="programming bug"):
        BrokenExtractor(api_key="test", model="test").extract(
            request,
            image_bytes=b"image",
        )


def test_intent_provider_timeout_falls_back_but_programming_error_propagates() -> None:
    class TimeoutResolver(OpenAISearchIntentResolver):
        def _request_intent(self, request, metadata):
            raise ProviderTimeout("provider timeout")

    class BrokenResolver(OpenAISearchIntentResolver):
        def _request_intent(self, request, metadata):
            raise RuntimeError("programming bug")

    request = AnalysisSearchRequest.model_validate(
        {
            "account_tier": "PAID",
            "request_id": "req-openai-intent",
            "prompt_text": "find a similar chart",
        }
    )
    metadata = ExtractedChartMetadata(
        symbol=None, interval=None, date_range=None, warnings=[]
    )

    fallback = TimeoutResolver(api_key="test", model="test").resolve(request, metadata)

    assert fallback.warnings[-1].code == "search_intent_interpretation_failed"
    with pytest.raises(RuntimeError, match="programming bug"):
        BrokenResolver(api_key="test", model="test").resolve(request, metadata)


def test_analysis_service_shares_one_openai_client_across_adapters() -> None:
    shared_client = OpenAIClient(
        "secret",
        20,
        client_factory=lambda **_kwargs: FakeSDKClient(FakeResponses()),
    )
    service = create_analysis_service(
        Settings(
            metadata_extractor_backend="openai",
            search_intent_resolver_backend="openai",
            openai_api_key="secret",
        ),
        openai_client=shared_client,
    )

    assert service.request_resolver.metadata_extractor.client is shared_client
    assert service.request_resolver.search_intent_resolver.client is shared_client


def test_create_app_builds_analysis_service_once(monkeypatch) -> None:
    settings = Settings(search_repository_backend="memory")
    service = object()
    calls = []

    def build_service(
        resolved_settings,
        *,
        openai_client=None,
        postgres_connection_factory=None,
    ):
        calls.append((resolved_settings, openai_client, postgres_connection_factory))
        return service

    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(main, "create_analysis_service", build_service)

    app = main.create_app()

    assert app.state.analysis_service is service
    assert calls == [(settings, None, None)]


def test_fastapi_lifespan_opens_and_closes_shared_openai_client(monkeypatch) -> None:
    class FakeManagedClient:
        opened = False
        closed = False

        def open(self) -> None:
            self.opened = True

        def close(self) -> None:
            self.closed = True

    managed_client = FakeManagedClient()
    settings = Settings(
        metadata_extractor_backend="openai",
        openai_api_key="secret",
    )
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(main, "OpenAIClient", lambda *_args, **_kwargs: managed_client)

    app = main.create_app()
    with TestClient(app):
        assert managed_client.opened is True

    assert managed_client.closed is True
