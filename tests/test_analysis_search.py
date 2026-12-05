from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from idempotency_support import install_passthrough_idempotency
from image_support import CANDLE_PNG

from app.application.bootstrap import build_analysis_service
from app.candle_features.models import CandleFeaturePoint, WindowFeature
from app.chart_interpretation.metadata.models import ExtractedChartMetadata
from app.chart_interpretation.shape.chart_shape import ImageShapeExtractor
from app.chart_interpretation.shape.shape_quality import (
    ImageExtractionQuality,
    ImageShapeExtractionResult,
)
from app.contracts.search import AnalysisSearchRequest, DateRange, SearchResultsRequest
from app.core.config import get_settings
from app.main import create_app
from app.market_data.adapters.memory_candles import (
    InMemoryMarketDataRepository,
    build_fixture_candles,
)
from app.market_data.adapters.memory_symbols import InMemoryMarketSymbolRepository
from app.market_data.intervals import interval_duration
from app.market_data.ports import MarketDataRepository
from app.market_data.resolver import MarketSymbolResolver
from app.query_preparation.models import PreparationFailure
from app.search_intent.options import candidate_intervals, candidate_pool_size
from app.shared.enums import CandleInterval, TimeframeMode
from app.shared.external_io import RepositoryResultLimitExceeded
from app.similarity_search.adapters.postgres_filters import _feature_table_name
from app.similarity_search.models import SearchOptions
from app.similarity_search.ports import (
    CandidateSearchRepository,
    FeatureTableNotFoundError,
)

_VALID_PNG = CANDLE_PNG


def test_database_extraction_confidence_is_independent_from_metadata_confidence() -> (
    None
):
    class LowConfidenceMetadataExtractor:
        def extract(self, request, image_bytes=None, image_filename=None):
            return ExtractedChartMetadata(
                symbol="BTCUSDT",
                interval=CandleInterval.ONE_HOUR,
                date_range=DateRange(
                    start_time=datetime(2024, 1, 1, tzinfo=timezone.utc),
                    end_time=datetime(2024, 1, 3, tzinfo=timezone.utc),
                ),
                confidence=0.4,
                warnings=[],
            )

    service = build_analysis_service(
        metadata_extractor=LowConfidenceMetadataExtractor()
    )

    response = service.extract_input_pattern(
        AnalysisSearchRequest.model_validate(
            {
                "request_id": "req-db-extraction-confidence",
                "search_options": {
                    "search_profile": "fixed_window",
                    "top_k": 10,
                },
            }
        )
    )

    assert response.status == "ok"
    assert response.input_pattern is not None
    assert response.input_pattern.extraction_method == "database"
    assert response.input_pattern.extraction_confidence == 1.0
    assert response.input_pattern.source_chart.confidence == 0.4


def test_analysis_search_needs_clarification_when_metadata_is_missing(
    monkeypatch,
) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.post(
        "/api/v1/analysis/search",
        json={
            "request_id": "req-001",
            "prompt_text": "Find similar chart windows.",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "needs_clarification"
    assert body["missing_fields"] == ["symbol", "timeframe", "image"]
    assert body["warnings"][-1]["code"] == "missing_chart_metadata"


@pytest.mark.parametrize(
    "group", [("5m", "15m", "30m"), ("1h", "4h"), ("1d", "3d"), ("1w",)]
)
def test_same_time_unit_is_symmetric_for_every_supported_interval(group) -> None:
    expected = tuple(map(CandleInterval, group))
    for interval in expected: assert candidate_intervals(TimeframeMode.SAME_TIME_UNIT, interval) == expected  # fmt: skip # noqa: E701


def test_short_interval_duration_is_supported() -> None:
    assert interval_duration(CandleInterval.FIVE_MINUTES) == timedelta(minutes=5)
    assert interval_duration(CandleInterval.FIFTEEN_MINUTES) == timedelta(minutes=15)
    assert interval_duration(CandleInterval.THIRTY_MINUTES) == timedelta(minutes=30)


def test_initial_window_size_is_rejected(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.post(
        "/api/v1/analysis/search",
        json={
            "request_id": "req-window-168",
            "symbol": "BTCUSDT",
            "interval": "5m",
            "date_range": {
                "start_time": "2024-01-01T00:00:00+00:00",
                "end_time": "2024-01-01T12:00:00+00:00",
            },
            "search_options": {"window_size": 48},
        },
    )

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"][-1] == "window_size"


def test_external_chart_image_search_does_not_require_crypto_metadata() -> None:
    class ForbiddenMarketDataRepository(MarketDataRepository):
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
            raise AssertionError(
                "external image-only queries must not look up source OHLCV"
            )

    class FixtureImageShapeExtractor(ImageShapeExtractor):
        def extract_shape_points(self, metadata, image_bytes, target_window_size):
            assert image_bytes == CANDLE_PNG
            return ImageShapeExtractionResult(
                points=[
                    CandleFeaturePoint(
                        price_level=index / 23,
                        signed_body_ratio=0.2 if index % 2 == 0 else -0.2,
                        upper_wick_ratio=0.1,
                        lower_wick_ratio=0.1,
                    )
                    for index in range(24)
                ],
                quality=ImageExtractionQuality(
                    chart_region_detected=True,
                    candle_count_estimate=24,
                    body_detection_ratio=1.0,
                    wick_detection_ratio=1.0,
                    quality_score=1.0,
                ),
                warnings=[],
            )

    service = build_analysis_service(
        market_data=ForbiddenMarketDataRepository(),
        image_shape_extractor=FixtureImageShapeExtractor(),
    )
    request = AnalysisSearchRequest.model_validate(
        {
            "request_id": "req-external-image",
            "sourceChart": {
                "sourceType": "image",
                "assetClass": "stock",
                "instrumentName": "온코닉테라퓨틱스",
                "instrumentType": "common_stock",
            },
            "search_options": {"search_profile": "fixed_window", "top_k": 10},
        }
    )
    response = service.search(
        request,
        image_bytes=CANDLE_PNG,
    )

    assert response.status == "ok"
    assert response.query_source == "image_extracted"
    assert response.query is not None
    assert response.query.symbol is None
    assert response.query.interval is None
    assert response.input_pattern is not None
    assert response.input_pattern.source_chart is not None
    assert response.input_pattern.source_chart.asset_class == "equity"
    assert response.input_pattern.source_chart.instrument_name == "온코닉테라퓨틱스"
    assert response.search_context is not None
    assert response.search_context.symbol is None
    assert response.search_context.timeframe is None
    assert len(response.results) == 10
    assert "db_ohlcv_not_found" not in {warning.code for warning in response.warnings}

    input_response = service.extract_input_pattern(request, image_bytes=CANDLE_PNG)
    assert input_response.input_pattern is not None
    assert input_response.search_context is not None
    assert input_response.effective_search_options is not None
    progressive_response = service.search_results(
        SearchResultsRequest(
            request_id=request.request_id,
            input_pattern=input_response.input_pattern,
            search_context=input_response.search_context,
            search_options=input_response.effective_search_options,
        )
    )
    assert progressive_response.status == "ok"
    assert progressive_response.result_set is not None
    assert progressive_response.result_set.result_count == 10


def test_analysis_search_uses_prompt_intent_before_missing_metadata_check(
    monkeypatch,
) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.post(
        "/api/v1/analysis/search",
        json={
            "request_id": "req-intent-service",
            "prompt_text": "BTC 1시간봉에서 선물만 보고 ETH는 제외, 거래량 모양도 비슷한 구간",
            "date_range": {
                "start_time": "2024-01-01T00:00:00+00:00",
                "end_time": "2024-01-03T00:00:00+00:00",
            },
            "search_options": {
                "search_profile": "fixed_window",
                "top_k": 10,
            },
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["query"]["symbol"] == "BTCUSDT"
    assert body["query"]["interval"] == "1h"
    assert body["search_options"]["filters"]["market_types"] == ["USD_M_FUTURES"]
    assert body["search_options"]["filters"]["exclude_symbols"] == ["ETHUSDT"]
    assert body["search_options"]["rerank_weights"]["volume_pattern"] == 0.3


def test_analysis_search_returns_ranked_candidates_with_fixture_adapters(
    monkeypatch,
) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.post(
        "/api/v1/analysis/search",
        json={
            "request_id": "req-002",
            "thread_id": "thread-001",
            "user_message_id": "message-001",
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
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["search_profile"] == "fixed_window"
    assert body["query_source"] == "db_ohlcv"
    assert body["query"] == {
        "symbol": "BTCUSDT",
        "interval": "1h",
        "range_start": "2024-01-01T00:00:00Z",
        "range_end": "2024-01-03T00:00:00Z",
        "detected_candle_count": 48,
        "search_profile": "fixed_window",
        "window_size": 48,
        "distance_metric": "l2",
        "feature_version": "chart-window-v1",
    }
    assert len(body["results"]) == 10
    assert body["results"][0]["rank"] == 1
    assert body["results"][0]["window"] == {
        "search_profile": "fixed_window",
        "window_size": 48,
    }
    assert 0 <= body["results"][0]["score"] <= 1


def test_analysis_search_uses_ten_times_result_limit_for_candidate_pool(
    monkeypatch,
) -> None:
    assert candidate_pool_size(10) == 100
    assert candidate_pool_size(20) == 200
    assert candidate_pool_size(30) == 300

    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.post(
        "/api/v1/analysis/search",
        json={
            "request_id": "req-result-limit",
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
        },
    )

    assert response.status_code == 200
    assert len(response.json()["results"]) == 10


def test_analysis_search_requires_search_profile_for_search(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.post(
        "/api/v1/analysis/search",
        json={
            "request_id": "req-003",
            "symbol": "BTCUSDT",
            "interval": "1h",
            "date_range": {
                "start_time": "2024-01-01T00:00:00+00:00",
                "end_time": "2024-01-03T00:00:00+00:00",
            },
            "search_options": {
                "top_k": 10,
            },
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "invalid_request"
    assert body["warnings"][0]["code"] == "invalid_search_option"


def test_analysis_search_rejects_unsupported_cosine_distance_metric(
    monkeypatch,
) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.post(
        "/api/v1/analysis/search",
        json={
            "request_id": "req-cosine",
            "symbol": "BTCUSDT",
            "interval": "1h",
            "date_range": {
                "start_time": "2024-01-01T00:00:00+00:00",
                "end_time": "2024-01-03T00:00:00+00:00",
            },
            "search_options": {
                "search_profile": "fixed_window",
                "distance_metric": "cosine",
            },
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "invalid_request"
    assert body["warnings"][0]["code"] == "invalid_search_option"
    assert "future experiments" in body["warnings"][0]["message"]


def test_analysis_search_rejects_ambiguous_volume_candidate_filter(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.post(
        "/api/v1/analysis/search",
        json={
            "request_id": "req-volume-filter",
            "symbol": "BTCUSDT",
            "interval": "1h",
            "date_range": {
                "start_time": "2024-01-01T00:00:00+00:00",
                "end_time": "2024-01-03T00:00:00+00:00",
            },
            "search_options": {
                "search_profile": "fixed_window",
                "filters": {
                    "min_quote_volume": 1000000,
                },
            },
        },
    )

    assert response.status_code == 422


def test_analysis_search_accepts_quote_volume_candidate_filters(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.post(
        "/api/v1/analysis/search",
        json={
            "request_id": "req-volume-filter-ok",
            "symbol": "BTCUSDT",
            "interval": "1h",
            "date_range": {
                "start_time": "2024-01-01T00:00:00+00:00",
                "end_time": "2024-01-03T00:00:00+00:00",
            },
            "search_options": {
                "search_profile": "fixed_window",
                "top_k": 10,
                "filters": {
                    "min_avg_quote_volume": 0,
                    "min_max_quote_volume": 0,
                    "min_total_quote_volume": 0,
                    "min_volume_spike_ratio": 0,
                },
            },
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["results"]
    assert body["results"][0]["metadata"]["avg_quote_volume"] is not None
    assert body["search_options"]["filters"]["min_total_quote_volume"] == 0


@pytest.mark.parametrize(
    ("filter_name", "filter_value"),
    [
        ("min_avg_quote_volume", 1_000_000_000),
        ("min_max_quote_volume", 1_000_000_000),
        ("min_total_quote_volume", 1_000_000_000_000),
        ("min_volume_spike_ratio", 100),
    ],
)
def test_analysis_search_applies_quote_volume_candidate_filters(
    monkeypatch,
    filter_name: str,
    filter_value: float,
) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.post(
        "/api/v1/analysis/search",
        json={
            "request_id": f"req-{filter_name}",
            "symbol": "BTCUSDT",
            "interval": "1h",
            "date_range": {
                "start_time": "2024-01-01T00:00:00+00:00",
                "end_time": "2024-01-03T00:00:00+00:00",
            },
            "search_options": {
                "search_profile": "fixed_window",
                "top_k": 10,
                "filters": {
                    filter_name: filter_value,
                },
            },
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "not_found"
    assert body["warnings"][0]["code"] == "low_candidate_count"


def test_analysis_search_applies_metadata_filters_with_fixture_adapters(
    monkeypatch,
) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.post(
        "/api/v1/analysis/search",
        json={
            "request_id": "req-filter",
            "symbol": "BTCUSDT",
            "interval": "1h",
            "date_range": {
                "start_time": "2024-01-01T00:00:00+00:00",
                "end_time": "2024-01-03T00:00:00+00:00",
            },
            "search_options": {
                "search_profile": "fixed_window",
                "top_k": 10,
                "filters": {
                    "exclude_symbols": ["BTCUSDT"],
                    "market_types": ["USD_M_FUTURES"],
                },
            },
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert {result["symbol"] for result in body["results"]} == {"ETHUSDT"}


def test_analysis_search_applies_same_symbol_scope(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.post(
        "/api/v1/analysis/search",
        json={
            "request_id": "req-same-symbol",
            "symbol": "BTCUSDT",
            "interval": "1h",
            "date_range": {
                "start_time": "2024-01-01T00:00:00+00:00",
                "end_time": "2024-01-03T00:00:00+00:00",
            },
            "search_options": {
                "search_profile": "fixed_window",
                "top_k": 30,
                "filters": {
                    "symbol_mode": "SAME_SYMBOL_ONLY",
                },
            },
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert {result["symbol"] for result in body["results"]} == {"BTCUSDT"}
    assert body["search_options"]["filters"]["symbol_mode"] == "SAME_SYMBOL_ONLY"


def test_analysis_search_applies_exact_timeframe_scope(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.post(
        "/api/v1/analysis/search",
        json={
            "request_id": "req-exact-timeframe",
            "symbol": "BTCUSDT",
            "interval": "1h",
            "date_range": {
                "start_time": "2024-01-01T00:00:00+00:00",
                "end_time": "2024-01-03T00:00:00+00:00",
            },
            "search_options": {
                "search_profile": "fixed_window",
                "top_k": 30,
                "filters": {
                    "timeframe_mode": "EXACT_TIMEFRAME",
                },
            },
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert {result["interval"] for result in body["results"]} == {"1h"}
    assert body["search_options"]["filters"]["timeframe_mode"] == "EXACT_TIMEFRAME"


def test_analysis_search_supports_short_interval_exact_scope(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.post(
        "/api/v1/analysis/search",
        json={
            "request_id": "req-exact-15m",
            "symbol": "BTCUSDT",
            "interval": "15m",
            "date_range": {
                "start_time": "2024-01-01T00:00:00+00:00",
                "end_time": "2024-01-01T12:00:00+00:00",
            },
            "search_options": {
                "search_profile": "fixed_window",
                "top_k": 30,
                "filters": {"timeframe_mode": "EXACT_TIMEFRAME"},
            },
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert {result["interval"] for result in body["results"]} == {"15m"}
    assert {result["symbol"] for result in body["results"]} <= {"BTCUSDT", "ETHUSDT"}


def test_analysis_search_applies_same_time_unit_scope(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.post(
        "/api/v1/analysis/search",
        json={
            "request_id": "req-same-time-unit",
            "symbol": "BTCUSDT",
            "interval": "1h",
            "date_range": {
                "start_time": "2024-01-01T00:00:00+00:00",
                "end_time": "2024-01-03T00:00:00+00:00",
            },
            "search_options": {
                "search_profile": "fixed_window",
                "top_k": 20,
                "filters": {
                    "timeframe_mode": "SAME_TIME_UNIT",
                },
            },
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert {result["interval"] for result in body["results"]} == {"1h", "4h"}
    assert body["search_options"]["filters"]["timeframe_mode"] == "SAME_TIME_UNIT"


def test_analysis_search_requires_instrument_type_for_same_instrument_scope(
    monkeypatch,
) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    app = create_app()
    install_passthrough_idempotency(app)
    client = TestClient(app)

    prepared = client.post(
        "/api/v1/searches/input-pattern",
        headers={
            "Idempotency-Key": "chart-search:req-same-instrument-missing:input-pattern"
        },
        data={
            "request": (
                '{"request_id":"req-same-instrument-missing",'
                '"search_options":{"search_profile":"fixed_window","top_k":10,'
                '"filters":{"instrument_type_scope":"SAME_INSTRUMENT_TYPE"}}}'
            )
        },
        files={
            "image": ("BTCUSDT_1h_2024-01-01_2024-01-03.png", _VALID_PNG, "image/png")
        },
    ).json()
    prepared["search_context"]["instrumentType"] = None

    response = client.post(
        "/api/v1/searches/results",
        headers={"Idempotency-Key": "chart-search:req-same-instrument-missing:results"},
        json={
            "request_id": "req-same-instrument-missing",
            "input_pattern": prepared["input_pattern"],
            "search_context": prepared["search_context"],
            "search_options": prepared["effective_search_options"],
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "needs_clarification"
    assert body["missing_fields"] == ["instrument_type"]
    assert body["warnings"] == [{"code": "missing_chart_metadata", "message": None}]


def test_progressive_results_uses_timeframe_clarification_code(
    monkeypatch,
) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    app = create_app()
    install_passthrough_idempotency(app)
    client = TestClient(app)

    prepared = client.post(
        "/api/v1/searches/input-pattern",
        headers={"Idempotency-Key": "chart-search:req-timeframe-missing:input-pattern"},
        data={
            "request": (
                '{"request_id":"req-timeframe-missing",'
                '"search_options":{"search_profile":"fixed_window","top_k":10,'
                '"filters":{"timeframe_mode":"EXACT_TIMEFRAME"}}}'
            )
        },
        files={
            "image": ("BTCUSDT_1h_2024-01-01_2024-01-03.png", _VALID_PNG, "image/png")
        },
    ).json()
    prepared["search_context"]["timeframe"] = None

    response = client.post(
        "/api/v1/searches/results",
        headers={"Idempotency-Key": "chart-search:req-timeframe-missing:results"},
        json={
            "request_id": "req-timeframe-missing",
            "input_pattern": prepared["input_pattern"],
            "search_context": prepared["search_context"],
            "search_options": prepared["effective_search_options"],
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "needs_clarification"
    assert body["missing_fields"] == ["timeframe"]
    assert body["warnings"] == [{"code": "missing_chart_metadata", "message": None}]


def test_integrated_scope_uses_timeframe_clarification_code() -> None:
    class MissingTimeframeMetadataExtractor:
        def extract(self, request, image_bytes=None, image_filename=None):
            return ExtractedChartMetadata(
                symbol="BTCUSDT",
                interval=None,
                date_range=DateRange(
                    start_time=datetime(2024, 1, 1, tzinfo=timezone.utc),
                    end_time=datetime(2024, 1, 3, tzinfo=timezone.utc),
                ),
                warnings=[],
            )

    service = build_analysis_service(
        metadata_extractor=MissingTimeframeMetadataExtractor()
    )
    request = AnalysisSearchRequest.model_validate(
        {
            "request_id": "req-integrated-timeframe-missing",
            "search_options": {
                "search_profile": "fixed_window",
                "top_k": 10,
                "filters": {"timeframe_mode": "EXACT_TIMEFRAME"},
            },
        }
    )

    response = service.search(request, image_bytes=CANDLE_PNG)

    assert response.status == "needs_clarification"
    assert response.missing_fields == ["timeframe"]
    assert [warning.code for warning in response.warnings] == ["missing_chart_metadata"]


def test_integrated_scope_validation_skips_query_preparation() -> None:
    class MissingSymbolMetadataExtractor:
        def extract(self, request, image_bytes=None, image_filename=None):
            return ExtractedChartMetadata(
                symbol=None,
                interval=CandleInterval.ONE_HOUR,
                date_range=DateRange(
                    start_time=datetime(2024, 1, 1, tzinfo=timezone.utc),
                    end_time=datetime(2024, 1, 3, tzinfo=timezone.utc),
                ),
                warnings=[],
            )

    class UnexpectedMarketDataRepository(MarketDataRepository):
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
            raise AssertionError("scope validation must run before market-data lookup")

    class UnexpectedImageShapeExtractor(ImageShapeExtractor):
        def extract_shape_points(self, metadata, image_bytes, target_window_size):
            raise AssertionError(
                "scope validation must run before image feature extraction"
            )

    service = build_analysis_service(
        metadata_extractor=MissingSymbolMetadataExtractor(),
        market_data=UnexpectedMarketDataRepository(),
        image_shape_extractor=UnexpectedImageShapeExtractor(),
    )
    request = AnalysisSearchRequest.model_validate(
        {
            "request_id": "req-integrated-early-scope",
            "search_options": {
                "search_profile": "fixed_window",
                "top_k": 10,
                "filters": {"symbol_mode": "SAME_SYMBOL_ONLY"},
            },
        }
    )

    response = service.search(request, image_bytes=CANDLE_PNG)

    assert response.status == "needs_clarification"
    assert response.missing_fields == ["symbol"]
    assert response.input_pattern is None
    assert response.search_context is None


def test_input_pattern_scope_validation_skips_query_preparation() -> None:
    class MissingSymbolMetadataExtractor:
        def extract(self, request, image_bytes=None, image_filename=None):
            return ExtractedChartMetadata(
                symbol=None,
                interval=CandleInterval.ONE_HOUR,
                date_range=DateRange(
                    start_time=datetime(2024, 1, 1, tzinfo=timezone.utc),
                    end_time=datetime(2024, 1, 3, tzinfo=timezone.utc),
                ),
                warnings=[],
            )

    class UnexpectedMarketDataRepository(MarketDataRepository):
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
            raise AssertionError("scope validation must run before market-data lookup")

    class UnexpectedImageShapeExtractor(ImageShapeExtractor):
        def extract_shape_points(self, metadata, image_bytes, target_window_size):
            raise AssertionError(
                "scope validation must run before image feature extraction"
            )

    service = build_analysis_service(
        metadata_extractor=MissingSymbolMetadataExtractor(),
        market_data=UnexpectedMarketDataRepository(),
        image_shape_extractor=UnexpectedImageShapeExtractor(),
    )
    request = AnalysisSearchRequest.model_validate(
        {
            "request_id": "req-progressive-early-scope",
            "search_options": {
                "search_profile": "fixed_window",
                "top_k": 10,
                "filters": {"symbol_mode": "SAME_SYMBOL_ONLY"},
            },
        }
    )

    response = service.extract_input_pattern(request, image_bytes=CANDLE_PNG)

    assert response.status == "needs_clarification"
    assert response.missing_fields == ["symbol"]
    assert response.input_pattern is None
    assert response.search_context is None


def test_analysis_search_applies_same_instrument_scope_when_market_type_is_known(
    monkeypatch,
) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.post(
        "/api/v1/analysis/search",
        json={
            "request_id": "req-same-instrument",
            "symbol": "BTCUSDT",
            "interval": "1h",
            "date_range": {
                "start_time": "2024-01-01T00:00:00+00:00",
                "end_time": "2024-01-03T00:00:00+00:00",
            },
            "search_options": {
                "search_profile": "fixed_window",
                "top_k": 10,
                "filters": {
                    "market_types": ["USD_M_FUTURES"],
                    "instrument_type_scope": "SAME_INSTRUMENT_TYPE",
                },
            },
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert {result["metadata"]["market_type"] for result in body["results"]} == {
        "USD_M_FUTURES"
    }
    assert (
        body["search_options"]["filters"]["instrument_type_scope"]
        == "SAME_INSTRUMENT_TYPE"
    )


def test_analysis_search_returns_not_found_when_filters_remove_all_candidates(
    monkeypatch,
) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.post(
        "/api/v1/analysis/search",
        json={
            "request_id": "req-filter-empty",
            "symbol": "BTCUSDT",
            "interval": "1h",
            "date_range": {
                "start_time": "2024-01-01T00:00:00+00:00",
                "end_time": "2024-01-03T00:00:00+00:00",
            },
            "search_options": {
                "search_profile": "fixed_window",
                "top_k": 10,
                "filters": {
                    "market_types": ["SPOT"],
                },
            },
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "not_found"
    assert body["warnings"][0]["code"] == "low_candidate_count"


def test_fixed_window_feature_table_names_use_fixed_prefix() -> None:
    assert _feature_table_name(12) == "chart_window_feature_fixed_12"
    assert _feature_table_name(24) == "chart_window_feature_fixed_24"
    assert _feature_table_name(48) == "chart_window_feature_fixed_48"
    assert _feature_table_name(72) == "chart_window_feature_fixed_72"
    assert _feature_table_name(96) == "chart_window_feature_fixed_96"
    assert _feature_table_name(120) == "chart_window_feature_fixed_120"
    assert _feature_table_name(144) == "chart_window_feature_fixed_144"


def test_feature_table_missing_returns_structured_not_found() -> None:
    class MissingFeatureTableCandidateSearch(CandidateSearchRepository):
        def search(
            self,
            query_feature: WindowFeature,
            interval: CandleInterval,
            options: SearchOptions,
        ) -> list:
            raise FeatureTableNotFoundError("chart_window_feature_fixed_48")

    service = build_analysis_service(
        market_data=InMemoryMarketDataRepository(),
        candidate_search=MissingFeatureTableCandidateSearch(),
    )

    response = service.search(
        AnalysisSearchRequest.model_validate(
            {
                "request_id": "req-004",
                "symbol": "BTCUSDT",
                "interval": "1h",
                "date_range": {
                    "start_time": "2024-01-01T00:00:00+00:00",
                    "end_time": "2024-01-03T00:00:00+00:00",
                },
                "search_options": {
                    "search_profile": "fixed_window",
                },
            }
        )
    )

    assert response.status == "not_found"
    assert response.warnings[0].code == "feature_table_not_found"


@pytest.mark.parametrize(
    "venue, expected_source", [("BYBIT", "image_extracted"), ("BINANCE", "db_ohlcv")]
)
def test_dated_crypto_chart_preserves_its_source_venue(venue, expected_source):
    request = AnalysisSearchRequest.model_validate(
        {
            "request_id": "req-source-venue",
            "sourceChart": {
                "assetClass": "crypto",
                "exchange": venue,
                "symbol": "BTCUSDT",
                "productForm": "derivative",
                "interval": "1h",
                "dateRange": {
                    "start_time": "2024-01-01T00:00:00Z",
                    "end_time": "2024-01-03T00:00:00Z",
                },
            },
            "search_options": {"search_profile": "fixed_window"},
        }
    )
    response = build_analysis_service().search(request, image_bytes=CANDLE_PNG)
    assert response.status == "ok"
    assert response.query_source == expected_source
    assert response.input_pattern.source_chart.exchange == venue


def test_input_pattern_uses_catalog_identity_when_exchange_is_not_market() -> None:
    class TradingViewMetadataExtractor:
        def extract(self, request, image_bytes=None, image_filename=None):
            return ExtractedChartMetadata(
                symbol="BTCUSDT",
                interval=CandleInterval.ONE_HOUR,
                date_range=DateRange(
                    start_time=datetime(2024, 1, 1, tzinfo=timezone.utc),
                    end_time=datetime(2024, 1, 3, tzinfo=timezone.utc),
                ),
                warnings=[],
                exchange="TRADINGVIEW",
            )

    service = build_analysis_service(metadata_extractor=TradingViewMetadataExtractor())

    response = service.extract_input_pattern(
        AnalysisSearchRequest.model_validate(
            {
                "request_id": "req-tradingview-crypto-asset-class",
                "search_options": {
                    "search_profile": "fixed_window",
                    "top_k": 10,
                },
            }
        )
    )

    assert response.status == "ok"
    assert response.input_pattern is not None
    assert response.input_pattern.asset_class == "crypto"
    assert response.input_pattern.symbol == "BTCUSDT"
    assert response.input_pattern.exchange == "BINANCE"


def test_input_pattern_normalizes_bare_crypto_base_symbol() -> None:
    service = build_analysis_service()

    response = service.extract_input_pattern(
        AnalysisSearchRequest.model_validate(
            {
                "request_id": "req-bare-btc-symbol",
                "symbol": "BTC",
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

    assert response.status == "ok"
    assert response.input_pattern is not None
    assert response.search_context is not None
    assert response.input_pattern.symbol == "BTCUSDT"
    assert response.search_context.symbol == "BTCUSDT"


def test_typed_market_data_failure_returns_structured_failed_response() -> None:
    class LimitedMarketDataRepository(MarketDataRepository):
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
            raise RepositoryResultLimitExceeded("source candle limit exceeded")

    service = build_analysis_service(market_data=LimitedMarketDataRepository())

    response = service.search(
        AnalysisSearchRequest.model_validate(
            {
                "request_id": "req-market-data-limit",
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

    assert response.status == "failed"
    assert [warning.code for warning in response.warnings] == [
        "market_data_lookup_failed"
    ]


def test_unexpected_market_data_error_is_not_swallowed() -> None:
    class BrokenMarketDataRepository(MarketDataRepository):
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
            raise RuntimeError("programming bug")

    service = build_analysis_service(market_data=BrokenMarketDataRepository())
    request = AnalysisSearchRequest.model_validate(
        {
            "request_id": "req-market-data-programming-error",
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

    with pytest.raises(RuntimeError, match="programming bug"):
        service.search(request)


def test_db_miss_can_use_image_shape_points_without_fake_ohlcv() -> None:
    class EmptyMarketDataRepository(MarketDataRepository):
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
            return []

    class FixtureImageShapeExtractor(ImageShapeExtractor):
        def extract_shape_points(
            self,
            metadata: ExtractedChartMetadata,
            image_bytes: bytes | None,
            target_window_size: int,
        ):
            assert image_bytes == CANDLE_PNG
            assert target_window_size is None
            return ImageShapeExtractionResult(
                points=[
                    CandleFeaturePoint(
                        price_level=index / 47,
                        signed_body_ratio=0.45 if index % 2 == 0 else -0.25,
                        upper_wick_ratio=0.1,
                        lower_wick_ratio=0.15,
                    )
                    for index in range(48)
                ],
                quality=ImageExtractionQuality(
                    chart_region_detected=True,
                    candle_count_estimate=48,
                    body_detection_ratio=1.0,
                    wick_detection_ratio=1.0,
                    quality_score=1.0,
                ),
                warnings=[],
            )

    service = build_analysis_service(
        market_data=EmptyMarketDataRepository(),
        image_shape_extractor=FixtureImageShapeExtractor(),
    )

    response = service.search(
        AnalysisSearchRequest.model_validate(
            {
                "request_id": "req-007",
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
        ),
        image_bytes=CANDLE_PNG,
    )

    assert response.status == "ok"
    assert response.query_source == "image_extracted"
    assert response.query is not None
    assert response.query.detected_candle_count == 48
    assert "volume and volatility weights disabled" in (
        response.results[0].explanation or ""
    )


def test_image_shape_fallback_auto_selects_window_when_request_omits_window_size() -> (
    None
):
    class EmptyMarketDataRepository(MarketDataRepository):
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
            return []

    class FixtureImageShapeExtractor(ImageShapeExtractor):
        def extract_shape_points(
            self,
            metadata: ExtractedChartMetadata,
            image_bytes: bytes | None,
            target_window_size: int | None,
        ):
            assert image_bytes == CANDLE_PNG
            assert target_window_size is None
            return ImageShapeExtractionResult(
                points=[
                    CandleFeaturePoint(
                        price_level=index / 23,
                        signed_body_ratio=0.35 if index % 2 == 0 else -0.2,
                        upper_wick_ratio=0.1,
                        lower_wick_ratio=0.12,
                    )
                    for index in range(24)
                ],
                quality=ImageExtractionQuality(
                    chart_region_detected=True,
                    candle_count_estimate=24,
                    body_detection_ratio=1.0,
                    wick_detection_ratio=1.0,
                    quality_score=1.0,
                ),
                warnings=[],
            )

    service = build_analysis_service(
        market_data=EmptyMarketDataRepository(),
        image_shape_extractor=FixtureImageShapeExtractor(),
    )

    response = service.extract_input_pattern(
        AnalysisSearchRequest.model_validate(
            {
                "request_id": "req-auto-image-window",
                "symbol": "BTCUSDT",
                "interval": "1h",
                "date_range": {
                    "start_time": "2024-01-01T00:00:00+00:00",
                    "end_time": "2024-01-02T00:00:00+00:00",
                },
                "search_options": {
                    "search_profile": "fixed_window",
                    "top_k": 10,
                },
            }
        ),
        image_bytes=CANDLE_PNG,
    )

    assert response.status == "ok"
    assert response.input_pattern is not None
    assert response.search_context is not None
    assert response.input_pattern.point_count == 24
    assert response.search_context.window_size == 24


def test_partial_db_coverage_falls_back_to_image_shape_points() -> None:
    class PartialMarketDataRepository(MarketDataRepository):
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
            return build_fixture_candles(
                symbol="GUAUSDT",
                interval=CandleInterval.ONE_DAY,
                start_time=datetime(2026, 4, 12, 9, tzinfo=timezone.utc),
                step=timedelta(days=1),
                count=19,
            )

    class FixtureImageShapeExtractor(ImageShapeExtractor):
        def extract_shape_points(self, metadata, image_bytes, target_window_size):
            return ImageShapeExtractionResult(
                points=[
                    CandleFeaturePoint(
                        price_level=index / 47,
                        signed_body_ratio=0.2,
                        upper_wick_ratio=0.1,
                        lower_wick_ratio=0.1,
                    )
                    for index in range(48)
                ],
                quality=ImageExtractionQuality(
                    chart_region_detected=True,
                    candle_count_estimate=48,
                    body_detection_ratio=1.0,
                    wick_detection_ratio=1.0,
                    quality_score=1.0,
                ),
                warnings=[],
            )

    service = build_analysis_service(
        market_data=PartialMarketDataRepository(),
        image_shape_extractor=FixtureImageShapeExtractor(),
    )

    response = service.search(
        AnalysisSearchRequest.model_validate(
            {
                "request_id": "req-partial-db",
                "symbol": "GUAUSDT",
                "interval": "1d",
                "date_range": {
                    "start_time": "2026-04-12T09:00:00+00:00",
                    "end_time": "2026-06-19T09:00:00+00:00",
                },
                "search_options": {
                    "search_profile": "fixed_window",
                    "top_k": 10,
                },
            }
        ),
        image_bytes=CANDLE_PNG,
    )

    assert response.status == "ok"
    assert response.query_source == "image_extracted"
    assert [warning.code for warning in response.warnings][:2] == [
        "db_ohlcv_partial_coverage",
        "image_extracted_fallback",
    ]


def test_db_coverage_at_threshold_patches_large_tail_from_image() -> None:
    class RecentLagMarketDataRepository(MarketDataRepository):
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
            return build_fixture_candles(
                symbol="BTCUSDT",
                interval=CandleInterval.ONE_HOUR,
                start_time=start_time,
                step=timedelta(hours=1),
                count=34,
            )

    class FixtureImageShapeExtractor(ImageShapeExtractor):
        def extract_shape_points(self, metadata, image_bytes, target_window_size):
            assert image_bytes == CANDLE_PNG
            return ImageShapeExtractionResult(
                points=[
                    CandleFeaturePoint(
                        price_level=index / 47,
                        signed_body_ratio=0.25,
                        upper_wick_ratio=0.1,
                        lower_wick_ratio=0.1,
                    )
                    for index in range(48)
                ],
                quality=ImageExtractionQuality(
                    chart_region_detected=True,
                    candle_count_estimate=48,
                    body_detection_ratio=1.0,
                    wick_detection_ratio=1.0,
                    quality_score=0.8,
                ),
                warnings=[],
            )

    service = build_analysis_service(
        market_data=RecentLagMarketDataRepository(),
        image_shape_extractor=FixtureImageShapeExtractor(),
    )

    response = service.search(
        AnalysisSearchRequest.model_validate(
            {
                "request_id": "req-recent-lag",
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
        ),
        image_bytes=CANDLE_PNG,
    )

    assert response.status == "ok"
    assert response.query_source == "db_ohlcv_with_image_tail"
    assert response.input_pattern is not None
    assert response.input_pattern.extraction_method == "database_with_image_tail"
    assert response.input_pattern.extraction_confidence == pytest.approx(0.941667)
    assert [warning.code for warning in response.warnings[:2]] == [
        "db_ohlcv_recent_lag",
        "image_tail_patched",
    ]
    assert response.query is not None
    assert response.query.detected_candle_count == 48


def test_recent_tail_patch_failure_does_not_full_image_fallback() -> None:
    class RecentLagMarketDataRepository(MarketDataRepository):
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
            return build_fixture_candles(
                symbol="BTCUSDT",
                interval=CandleInterval.ONE_HOUR,
                start_time=start_time,
                step=timedelta(hours=1),
                count=46,
            )

    class InsufficientImageShapeExtractor(ImageShapeExtractor):
        def extract_shape_points(self, metadata, image_bytes, target_window_size):
            return ImageShapeExtractionResult(
                points=[
                    CandleFeaturePoint(
                        price_level=index / 2,
                        signed_body_ratio=0.25,
                        upper_wick_ratio=0.1,
                        lower_wick_ratio=0.1,
                    )
                    for index in range(2)
                ],
                quality=ImageExtractionQuality(
                    chart_region_detected=True,
                    candle_count_estimate=2,
                    body_detection_ratio=1.0,
                    wick_detection_ratio=1.0,
                    quality_score=1.0,
                ),
                warnings=[],
            )

    service = build_analysis_service(
        market_data=RecentLagMarketDataRepository(),
        image_shape_extractor=InsufficientImageShapeExtractor(),
    )

    response = service.search(
        AnalysisSearchRequest.model_validate(
            {
                "request_id": "req-tail-patch-failed",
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
        ),
        image_bytes=CANDLE_PNG,
    )

    assert response.status == "not_found"
    assert response.query_source == "db_ohlcv_with_image_tail"
    assert [warning.code for warning in response.warnings] == [
        "db_ohlcv_recent_lag",
        "image_tail_patch_failed",
    ]
    assert response.query is not None
    assert response.query.detected_candle_count == 48


def test_low_quality_image_shape_requires_replacement_image() -> None:
    class EmptyMarketDataRepository(MarketDataRepository):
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
            return []

    class LowQualityImageShapeExtractor(ImageShapeExtractor):
        def extract_shape_points(self, metadata, image_bytes, target_window_size):
            return ImageShapeExtractionResult(
                points=[
                    CandleFeaturePoint(
                        price_level=index / 47,
                        signed_body_ratio=0.1,
                        upper_wick_ratio=0.05,
                        lower_wick_ratio=0.05,
                    )
                    for index in range(48)
                ],
                quality=ImageExtractionQuality(
                    chart_region_detected=True,
                    candle_count_estimate=48,
                    body_detection_ratio=0.2,
                    wick_detection_ratio=0.1,
                    quality_score=0.34,
                ),
                warnings=[],
            )

    service = build_analysis_service(
        market_data=EmptyMarketDataRepository(),
        image_shape_extractor=LowQualityImageShapeExtractor(),
    )
    request = AnalysisSearchRequest.model_validate(
        {
            "request_id": "req-low-quality-image",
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

    response = service.search(request, image_bytes=CANDLE_PNG)

    assert response.status == "needs_clarification"
    assert response.missing_fields == ["image"]
    assert response.results == []
    assert response.warnings[-1].code == "low_image_quality"


def test_unknown_image_candle_count_requests_image_reattachment() -> None:
    class UnknownCountImageShapeExtractor(ImageShapeExtractor):
        def extract_shape_points(self, metadata, image_bytes, target_window_size):
            return ImageShapeExtractionResult(
                points=[],
                quality=ImageExtractionQuality(candle_count_estimate=None),
                warnings=[],
            )

    service = build_analysis_service(
        image_shape_extractor=UnknownCountImageShapeExtractor(),
    )
    metadata = ExtractedChartMetadata(
        symbol=None,
        interval=None,
        date_range=None,
        warnings=[],
    )

    failure = service.query_preparation.prepare(
        metadata=metadata,
        market_symbol=None,
        image_bytes=CANDLE_PNG,
    )

    assert isinstance(failure, PreparationFailure)
    assert failure.status == "needs_clarification"
    assert failure.missing_fields == ("image",)
    assert failure.warnings[-1].code == "image_candle_extraction_failed"


def test_low_quality_image_shape_is_not_used_for_tail_patch() -> None:
    class LowQualityImageShapeExtractor(ImageShapeExtractor):
        def extract_shape_points(self, metadata, image_bytes, target_window_size):
            return ImageShapeExtractionResult(
                points=[
                    CandleFeaturePoint(
                        price_level=index / 47,
                        signed_body_ratio=0.1,
                        upper_wick_ratio=0.05,
                        lower_wick_ratio=0.05,
                    )
                    for index in range(48)
                ],
                quality=ImageExtractionQuality(
                    chart_region_detected=True,
                    candle_count_estimate=48,
                    quality_score=0.34,
                ),
                warnings=[],
            )

    class RecentLagMarketDataRepository(MarketDataRepository):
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
            return build_fixture_candles(
                symbol=symbol,
                interval=interval,
                start_time=start_time,
                step=timedelta(hours=1),
                count=46,
            )

    service = build_analysis_service(
        market_data=RecentLagMarketDataRepository(),
        image_shape_extractor=LowQualityImageShapeExtractor(),
    )
    metadata = ExtractedChartMetadata(
        symbol="BTCUSDT",
        interval=CandleInterval.ONE_HOUR,
        date_range=DateRange(
            start_time="2024-01-01T00:00:00+00:00",
            end_time="2024-01-03T00:00:00+00:00",
        ),
        warnings=[],
    )
    failure = service.query_preparation.prepare(
        metadata=metadata,
        market_symbol=MarketSymbolResolver(InMemoryMarketSymbolRepository()).resolve(
            "BTCUSDT"
        ),
        image_bytes=CANDLE_PNG,
    )

    assert isinstance(failure, PreparationFailure)
    assert failure.status == "not_found"
    assert failure.warnings[-1].code == "image_tail_patch_failed"
