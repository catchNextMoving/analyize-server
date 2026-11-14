from fastapi.testclient import TestClient
from idempotency_support import install_passthrough_idempotency
from image_support import CANDLE_PNG

from app.application.bootstrap import build_analysis_service
from app.contracts.search import AnalysisSearchRequest, SearchResultsRequest
from app.core.config import get_settings
from app.main import create_app
from app.market_data.adapters.memory_candles import InMemoryMarketDataRepository
from app.similarity_search.ranking import RankingService

_VALID_PNG = CANDLE_PNG


def test_search_results_endpoint_returns_chart_targets(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    app = create_app()
    install_passthrough_idempotency(app)
    client = TestClient(app)

    input_pattern_response = client.post(
        "/api/v1/searches/input-pattern",
        headers={
            "Idempotency-Key": "chart-search:req-progressive-results:input-pattern"
        },
        data={
            "request": (
                '{"request_id":"req-progressive-results",'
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
    assert input_pattern_response.status_code == 200
    input_pattern_body = input_pattern_response.json()

    response = client.post(
        "/api/v1/searches/results",
        headers={"Idempotency-Key": "chart-search:req-progressive-results:results"},
        json={
            "request_id": "req-progressive-results",
            "input_pattern": input_pattern_body["input_pattern"],
            "search_context": input_pattern_body["search_context"],
            "search_options": {
                "search_profile": "fixed_window",
                "window_size": input_pattern_body["search_context"]["windowSize"],
                "top_k": 10,
            },
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["result_set"]["status"] == "succeeded"
    assert body["result_set"]["resultCount"] == 10
    assert body["result_set"]["chartPreviewLimit"] == 4
    first_result = body["result_set"]["results"][0]
    assert first_result["rank"] == 1
    assert 0 <= first_result["similarityScore"] <= 1
    assert first_result["candidateListing"]["listingId"] == "binance-perp-btcusdt"
    assert first_result["candidateListing"]["assetClass"] == "crypto"
    assert first_result["candidateListing"]["instrumentType"] == "perpetual_future"
    assert first_result["candidateListing"]["productForm"] == "derivative"
    assert first_result["chartTarget"]["listingId"] == "binance-perp-btcusdt"
    assert first_result["chartTarget"]["timeframe"] == "1h"
    assert isinstance(first_result["chartTarget"]["startTime"], int)


def test_search_results_endpoint_requires_search_context(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.post(
        "/api/v1/searches/results",
        json={
            "request_id": "req-missing-search-context",
            "input_pattern": {
                "assetClass": "crypto",
                "market": "BINANCE_USDT_FUTURES",
                "symbol": "BTCUSDT",
                "exchange": "BINANCE",
                "timeframe": "1h",
                "instrumentType": "perpetual",
                "dataProvider": "binance",
                "pointCount": 48,
                "extractionConfidence": 1.0,
                "points": [{"x": index, "y": index / 47} for index in range(48)],
            },
            "search_options": {
                "search_profile": "fixed_window",
                "window_size": 48,
                "top_k": 10,
            },
        },
    )

    assert response.status_code == 422


def test_search_results_rejects_mismatched_search_context_options() -> None:
    service = build_analysis_service()
    input_response = service.extract_input_pattern(
        AnalysisSearchRequest.model_validate(
            {
                "request_id": "req-progressive-option-mismatch",
                "symbol": "BTCUSDT",
                "interval": "1h",
                "date_range": {
                    "start_time": "2024-01-01T00:00:00+00:00",
                    "end_time": "2024-01-03T00:00:00+00:00",
                },
                "search_options": {
                    "search_profile": "fixed_window",
                    "top_k": 10,
                },
            }
        )
    )

    assert input_response.input_pattern is not None
    assert input_response.search_context is not None
    result_response = service.search_results(
        SearchResultsRequest.model_validate(
            {
                "request_id": "req-progressive-option-mismatch",
                "input_pattern": input_response.input_pattern.model_dump(by_alias=True),
                "search_context": input_response.search_context.model_dump(
                    by_alias=True
                ),
                "search_options": {
                    "search_profile": "fixed_window",
                    "window_size": 96,
                    "top_k": 10,
                },
            }
        )
    )

    assert result_response.status == "invalid_request"
    assert (
        result_response.warnings[0].message
        == "search_options.window_size must match search_context.windowSize"
    )


def test_search_results_rejects_incompatible_feature_version() -> None:
    service = build_analysis_service()
    input_response = service.extract_input_pattern(
        AnalysisSearchRequest.model_validate(
            {
                "request_id": "req-progressive-feature-version-mismatch",
                "symbol": "BTCUSDT",
                "interval": "1h",
                "date_range": {
                    "start_time": "2024-01-01T00:00:00+00:00",
                    "end_time": "2024-01-03T00:00:00+00:00",
                },
                "search_options": {
                    "search_profile": "fixed_window",
                    "top_k": 10,
                },
            }
        )
    )

    assert input_response.input_pattern is not None
    assert input_response.search_context is not None
    stale_search_context = input_response.search_context.model_copy(
        update={"feature_version": "chart-window-v0"}
    )
    result_response = service.search_results(
        SearchResultsRequest.model_validate(
            {
                "request_id": "req-progressive-feature-version-mismatch",
                "input_pattern": input_response.input_pattern.model_dump(by_alias=True),
                "search_context": stale_search_context.model_dump(by_alias=True),
                "search_options": {
                    "search_profile": "fixed_window",
                    "window_size": input_response.search_context.window_size,
                    "top_k": 10,
                },
            }
        )
    )

    assert result_response.status == "invalid_request"
    assert result_response.warnings[0].message == (
        "search_context.featureVersion is incompatible with the current search feature: "
        "expected=chart-window-v1, actual=chart-window-v0"
    )


def test_search_results_uses_search_context_source_and_reloads_query_candles() -> None:
    class SpyMarketDataRepository(InMemoryMarketDataRepository):
        def __init__(self) -> None:
            self.identities = []

        def get_candles(
            self,
            symbol,
            interval,
            start_time,
            end_time,
            *,
            exchange=None,
            market_type=None,
        ):
            self.identities.append((symbol, exchange, market_type))
            return super().get_candles(
                symbol,
                interval,
                start_time,
                end_time,
                exchange=exchange,
                market_type=market_type,
            )

    class SpyRankingService(RankingService):
        def __init__(self) -> None:
            super().__init__()
            self.query_candle_count = 0
            self.query_source = None

        def rerank(
            self, query_candles, candidates, weights, query_source, query_feature=None
        ):
            self.query_candle_count = len(query_candles)
            self.query_source = query_source
            return super().rerank(
                query_candles, candidates, weights, query_source, query_feature
            )

    ranking_service = SpyRankingService()
    market_data = SpyMarketDataRepository()
    service = build_analysis_service(
        market_data=market_data,
        ranking_service=ranking_service,
    )
    input_response = service.extract_input_pattern(
        AnalysisSearchRequest.model_validate(
            {
                "request_id": "req-progressive-rerank-source",
                "symbol": "BTCUSDT",
                "interval": "1h",
                "date_range": {
                    "start_time": "2024-01-01T00:00:00+00:00",
                    "end_time": "2024-01-03T00:00:00+00:00",
                },
                "search_options": {
                    "search_profile": "fixed_window",
                    "top_k": 10,
                },
            }
        )
    )

    assert input_response.input_pattern is not None
    assert input_response.search_context is not None
    result_response = service.search_results(
        SearchResultsRequest.model_validate(
            {
                "request_id": "req-progressive-rerank-source",
                "input_pattern": input_response.input_pattern.model_dump(by_alias=True),
                "search_context": input_response.search_context.model_dump(
                    by_alias=True
                ),
                "search_options": {
                    "search_profile": "fixed_window",
                    "window_size": input_response.search_context.window_size,
                    "top_k": 10,
                },
            }
        )
    )

    assert result_response.status == "ok"
    assert ranking_service.query_source == "db_ohlcv"
    assert ranking_service.query_candle_count == 48
    assert market_data.identities == [
        ("BTCUSDT", "BINANCE", "USD_M_FUTURES"),
        ("BTCUSDT", "BINANCE", "USD_M_FUTURES"),
    ]
