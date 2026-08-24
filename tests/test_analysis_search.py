import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.domain.enums import CandleInterval, TimeframeMode
from app.domain.intervals import interval_duration
from app.domain.models import CandleFeaturePoint, SearchOptions, WindowFeature
from app.external_io import RepositoryResultLimitExceeded
from app.features.chart_image import (
    ExtractedChartMetadata,
    ImageCandleExtractor,
    ImageExtractionQuality,
    ImageShapeExtractionResult,
    ImageShapeExtractor,
)
from app.main import create_app
from app.repositories.market_data import InMemoryMarketDataRepository, MarketDataRepository, build_fixture_candles
from app.repositories.market_symbol import InMemoryMarketSymbolRepository, MarketSymbol
from app.schemas.analysis import AnalysisSearchRequest, DateRange, SearchResultsRequest
from app.search.candidates import CandidateSearchRepository, FeatureTableNotFoundError, _feature_table_name
from app.services.ranking_service import RankingService
from app.services.analysis_service import AnalysisService
from app.services.market_symbol_resolver import MarketSymbolResolver
from app.services.search_options import candidate_intervals, candidate_pool_size


_VALID_PNG = (
    b"\x89PNG\r\n\x1a\n"
    + b"\x00" * 8
    + (1).to_bytes(4, "big")
    + (1).to_bytes(4, "big")
)


def test_analysis_search_needs_clarification_when_metadata_is_missing(monkeypatch) -> None:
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
    assert body["missing_fields"] == ["symbol", "interval", "date_range"]


def test_short_intervals_share_minute_time_unit() -> None:
    assert candidate_intervals(
        TimeframeMode.SAME_TIME_UNIT,
        CandleInterval.FIFTEEN_MINUTES,
    ) == (
        CandleInterval.FIVE_MINUTES,
        CandleInterval.FIFTEEN_MINUTES,
        CandleInterval.THIRTY_MINUTES,
    )


def test_short_interval_duration_is_supported() -> None:
    assert interval_duration(CandleInterval.FIVE_MINUTES) == timedelta(minutes=5)
    assert interval_duration(CandleInterval.FIFTEEN_MINUTES) == timedelta(minutes=15)
    assert interval_duration(CandleInterval.THIRTY_MINUTES) == timedelta(minutes=30)


def test_window_size_above_144_is_rejected(monkeypatch) -> None:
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
            "search_options": {"window_size": 168},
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
            raise AssertionError("external image-only queries must not look up source OHLCV")

    class FixtureImageShapeExtractor(ImageShapeExtractor):
        def extract_shape_points(self, metadata, image_bytes, target_window_size):
            assert image_bytes == b"external-stock-image"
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

    service = AnalysisService(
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
        image_bytes=b"external-stock-image",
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

    input_response = service.extract_input_pattern(request, image_bytes=b"external-stock-image")
    assert input_response.input_pattern is not None
    assert input_response.search_context is not None
    progressive_response = service.search_results(
        SearchResultsRequest(
            request_id=request.request_id,
            input_pattern=input_response.input_pattern,
            search_context=input_response.search_context,
            search_options=request.search_options,
        )
    )
    assert progressive_response.status == "ok"
    assert progressive_response.result_set is not None
    assert progressive_response.result_set.result_count == 10


def test_analysis_search_uses_prompt_intent_before_missing_metadata_check(monkeypatch) -> None:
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
                "window_size": 48,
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


def test_analysis_search_returns_ranked_candidates_with_fixture_adapters(monkeypatch) -> None:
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
                "window_size": 48,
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


def test_analysis_search_uses_ten_times_result_limit_for_candidate_pool(monkeypatch) -> None:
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
                "window_size": 48,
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
                "window_size": 48,
                "top_k": 10,
            },
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "invalid_request"
    assert body["warnings"][0]["code"] == "invalid_search_option"


def test_analysis_search_rejects_unsupported_cosine_distance_metric(monkeypatch) -> None:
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
                "window_size": 48,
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
                "window_size": 48,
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
                "window_size": 48,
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
                "window_size": 48,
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


def test_analysis_search_applies_metadata_filters_with_fixture_adapters(monkeypatch) -> None:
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
                "window_size": 48,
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
                "window_size": 48,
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
                "window_size": 48,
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
                "window_size": 48,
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
                "window_size": 48,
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


def test_analysis_search_requires_instrument_type_for_same_instrument_scope(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    prepared = client.post(
        "/api/v1/searches/input-pattern",
        data={
            "request": (
                '{"request_id":"req-same-instrument-missing",'
                '"search_options":{"search_profile":"fixed_window","window_size":48,"top_k":10}}'
            )
        },
        files={"image": ("BTCUSDT_1h_2024-01-01_2024-01-03.png", _VALID_PNG, "image/png")},
    ).json()
    prepared["search_context"]["instrumentType"] = None

    response = client.post(
        "/api/v1/searches/results",
        json={
            "request_id": "req-same-instrument-missing",
            "input_pattern": prepared["input_pattern"],
            "search_context": prepared["search_context"],
            "search_options": {
                "search_profile": "fixed_window",
                "window_size": 48,
                "top_k": 10,
                "filters": {"instrument_type_scope": "SAME_INSTRUMENT_TYPE"},
            },
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "needs_clarification"
    assert body["missing_fields"] == ["instrument_type"]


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
            raise AssertionError("scope validation must run before image feature extraction")

    service = AnalysisService(
        metadata_extractor=MissingSymbolMetadataExtractor(),
        market_data=UnexpectedMarketDataRepository(),
        image_shape_extractor=UnexpectedImageShapeExtractor(),
    )
    request = AnalysisSearchRequest.model_validate(
        {
            "request_id": "req-integrated-early-scope",
            "search_options": {
                "search_profile": "fixed_window",
                "window_size": 48,
                "top_k": 10,
                "filters": {"symbol_mode": "SAME_SYMBOL_ONLY"},
            },
        }
    )

    response = service.search(request, image_bytes=b"image")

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
            raise AssertionError("scope validation must run before image feature extraction")

    service = AnalysisService(
        metadata_extractor=MissingSymbolMetadataExtractor(),
        market_data=UnexpectedMarketDataRepository(),
        image_shape_extractor=UnexpectedImageShapeExtractor(),
    )
    request = AnalysisSearchRequest.model_validate(
        {
            "request_id": "req-progressive-early-scope",
            "search_options": {
                "search_profile": "fixed_window",
                "window_size": 48,
                "top_k": 10,
                "filters": {"symbol_mode": "SAME_SYMBOL_ONLY"},
            },
        }
    )

    response = service.extract_input_pattern(request, image_bytes=b"image")

    assert response.status == "needs_clarification"
    assert response.missing_fields == ["symbol"]
    assert response.input_pattern is None
    assert response.search_context is None


def test_analysis_search_applies_same_instrument_scope_when_market_type_is_known(monkeypatch) -> None:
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
                "window_size": 48,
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
    assert {result["metadata"]["market_type"] for result in body["results"]} == {"USD_M_FUTURES"}
    assert body["search_options"]["filters"]["instrument_type_scope"] == "SAME_INSTRUMENT_TYPE"


def test_analysis_search_returns_not_found_when_filters_remove_all_candidates(monkeypatch) -> None:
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
                "window_size": 48,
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

    service = AnalysisService(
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
                    "window_size": 48,
                },
            }
        )
    )

    assert response.status == "not_found"
    assert response.warnings[0].code == "feature_table_not_found"


def test_multipart_search_extracts_metadata_from_filename(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.post(
        "/api/v1/searches",
        data={
            "request": (
                '{"request_id":"req-005",'
                '"search_options":{"search_profile":"fixed_window","window_size":48,"top_k":10}}'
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
                "window_size": 48,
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


def test_multipart_input_pattern_endpoint_returns_progressive_contract(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.post(
        "/api/v1/searches/input-pattern",
        data={
            "request": (
                '{"request_id":"req-input-pattern",'
                '"search_options":{"search_profile":"fixed_window","window_size":48,"top_k":10}}'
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


def test_search_results_endpoint_returns_chart_targets(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    input_pattern_response = client.post(
        "/api/v1/searches/input-pattern",
        data={
            "request": (
                '{"request_id":"req-progressive-results",'
                '"search_options":{"search_profile":"fixed_window","window_size":48,"top_k":10}}'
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
        json={
            "request_id": "req-progressive-results",
            "input_pattern": input_pattern_body["input_pattern"],
            "search_context": input_pattern_body["search_context"],
            "search_options": {
                "search_profile": "fixed_window",
                "window_size": 48,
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


def test_market_symbol_resolver_prefers_catalog_over_hardcoded_usdt() -> None:
    resolver = MarketSymbolResolver(
        InMemoryMarketSymbolRepository(
            [
                MarketSymbol(
                    symbol="BTCUSDC",
                    market_type="SPOT",
                    exchange="BINANCE",
                    base_asset="BTC",
                    quote_asset="USDC",
                    status="TRADING",
                )
            ]
        )
    )

    resolved = resolver.resolve("BTCUSDC")

    assert resolved.symbol == "BTCUSDC"
    assert resolved.quote_asset == "USDC"
    assert resolved.asset_class == "crypto"
    assert resolved.listing_id == "binance-spot-btcusdc"


def test_market_symbol_resolver_infers_base_symbol_from_catalog() -> None:
    resolved = MarketSymbolResolver(InMemoryMarketSymbolRepository()).resolve("btc")

    assert resolved.symbol == "BTCUSDT"
    assert resolved.quote_asset == "USDT"
    assert resolved.asset_class == "crypto"
    assert resolved.is_inferred is True


def test_market_symbol_resolver_preserves_nullable_external_market_type() -> None:
    resolver = MarketSymbolResolver(
        InMemoryMarketSymbolRepository(
            [
                MarketSymbol(
                    symbol="AAPL",
                    market_type=None,
                    exchange="NASDAQ",
                    status="TRADING",
                )
            ]
        )
    )

    resolved = resolver.resolve("AAPL")

    assert resolved.symbol == "AAPL"
    assert resolved.exchange == "NASDAQ"
    assert resolved.market_type is None
    assert resolved.asset_class == "unknown"
    assert resolved.listing_id is None


def test_market_symbol_resolver_does_not_default_external_catalog_to_binance() -> None:
    resolver = MarketSymbolResolver(
        InMemoryMarketSymbolRepository(
            [
                MarketSymbol(
                    symbol="AAPL",
                    market_type="STOCK",
                    exchange=None,
                    status="TRADING",
                )
            ]
        )
    )

    resolved = resolver.resolve("AAPL")

    assert resolved.exchange is None
    assert resolved.market_type == "STOCK"
    assert resolved.asset_class == "unknown"
    assert resolved.data_provider is None
    assert resolved.listing_id is None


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

    service = AnalysisService(metadata_extractor=TradingViewMetadataExtractor())

    response = service.extract_input_pattern(
        AnalysisSearchRequest.model_validate(
            {
                "request_id": "req-tradingview-crypto-asset-class",
                "search_options": {
                    "search_profile": "fixed_window",
                    "window_size": 48,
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
    service = AnalysisService()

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
                    "window_size": 48,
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
    service = AnalysisService()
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
                    "window_size": 48,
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
                "search_context": input_response.search_context.model_dump(by_alias=True),
                "search_options": {
                    "search_profile": "fixed_window",
                    "window_size": 96,
                    "top_k": 10,
                },
            }
        )
    )

    assert result_response.status == "invalid_request"
    assert result_response.warnings[0].message == "search_options.window_size must match search_context.windowSize"


def test_search_results_rejects_incompatible_feature_version() -> None:
    service = AnalysisService()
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
                    "window_size": 48,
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
                    "window_size": 48,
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
            self.query_candle_count = 0
            self.query_source = None

        def rerank(self, query_candles, candidates, weights, query_source, query_feature=None):
            self.query_candle_count = len(query_candles)
            self.query_source = query_source
            return super().rerank(query_candles, candidates, weights, query_source, query_feature)

    ranking_service = SpyRankingService()
    market_data = SpyMarketDataRepository()
    service = AnalysisService(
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
                    "window_size": 48,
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
                "search_context": input_response.search_context.model_dump(by_alias=True),
                "search_options": {
                    "search_profile": "fixed_window",
                    "window_size": 48,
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


def test_multipart_search_compatibility_includes_progressive_snapshot(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.post(
        "/api/v1/searches",
        data={
            "request": (
                '{"request_id":"req-progressive-compat",'
                '"search_options":{"search_profile":"fixed_window","window_size":48,"top_k":10}}'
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
    assert body["result_set"]["results"][0]["chartTarget"]["listingId"] == "binance-perp-btcusdt"


def test_multipart_search_accepts_standard_spring_style_multipart(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    monkeypatch.setenv("METADATA_EXTRACTOR_BACKEND", "heuristic")
    get_settings.cache_clear()
    client = TestClient(create_app())

    image_path = Path(__file__).resolve().parents[2] / "backend" / "weasel" / "testsrc" / "testImg1-display-target100kb.jpg"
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


def test_multipart_search_rejects_nonstandard_extended_request_part_name(monkeypatch) -> None:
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
                "window_size": 48,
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
                '"search_options":{"search_profile":"fixed_window","window_size":48,"top_k":10}}'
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
                '"search_options":{"search_profile":"fixed_window","window_size":48,"top_k":10}}'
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
                '"search_options":{"search_profile":"fixed_window","window_size":48,"top_k":10}}'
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
                '"search_options":{"search_profile":"fixed_window","window_size":48,"top_k":10}}'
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
            "window_size": 48,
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


def test_db_miss_can_fallback_to_image_extracted_candles() -> None:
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

    class FixtureImageCandleExtractor(ImageCandleExtractor):
        def extract_candles(
            self,
            metadata: ExtractedChartMetadata,
            image_bytes: bytes | None,
            target_window_size: int,
        ):
            assert image_bytes == b"image"
            assert target_window_size == 48
            assert metadata.symbol == "BTCUSDT"
            return build_fixture_candles(
                symbol="BTCUSDT",
                interval=CandleInterval.ONE_HOUR,
                count=48,
            )

    service = AnalysisService(
        market_data=EmptyMarketDataRepository(),
        image_candle_extractor=FixtureImageCandleExtractor(),
    )

    response = service.search(
        AnalysisSearchRequest.model_validate(
            {
                "request_id": "req-006",
                "symbol": "BTCUSDT",
                "interval": "1h",
                "date_range": {
                    "start_time": "2024-01-01T00:00:00+00:00",
                    "end_time": "2024-01-03T00:00:00+00:00",
                },
                "search_options": {
                    "search_profile": "fixed_window",
                    "window_size": 48,
                    "top_k": 10,
                },
            }
        ),
        image_bytes=b"image",
    )

    assert response.status == "ok"
    assert response.query_source == "image_extracted"
    assert response.input_pattern is not None
    assert response.input_pattern.extraction_method == "image_fallback"
    assert [warning.code for warning in response.warnings][:2] == [
        "db_ohlcv_not_found",
        "image_extracted_fallback",
    ]
    assert response.results[0].scores.volume_pattern >= 0
    assert "volume and volatility weights disabled" in (response.results[0].explanation or "")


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

    service = AnalysisService(market_data=LimitedMarketDataRepository())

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
                    "window_size": 48,
                    "top_k": 10,
                },
            }
        )
    )

    assert response.status == "failed"
    assert [warning.code for warning in response.warnings] == ["market_data_lookup_failed"]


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

    service = AnalysisService(market_data=BrokenMarketDataRepository())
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
                "window_size": 48,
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
            assert image_bytes == b"image"
            assert target_window_size == 48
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

    service = AnalysisService(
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
                    "window_size": 48,
                    "top_k": 10,
                },
            }
        ),
        image_bytes=b"image",
    )

    assert response.status == "ok"
    assert response.query_source == "image_extracted"
    assert response.query is not None
    assert response.query.detected_candle_count == 48
    assert "volume and volatility weights disabled" in (response.results[0].explanation or "")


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

    service = AnalysisService(market_data=LimitedMarketDataRepository())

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
                    "window_size": 48,
                    "top_k": 10,
                },
            }
        )
    )

    assert response.status == "failed"
    assert [warning.code for warning in response.warnings] == ["market_data_lookup_failed"]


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

    service = AnalysisService(market_data=BrokenMarketDataRepository())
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
                "window_size": 48,
                "top_k": 10,
            },
        }
    )

    with pytest.raises(RuntimeError, match="programming bug"):
        service.search(request)


def test_image_shape_fallback_auto_selects_window_when_request_omits_window_size() -> None:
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
            assert image_bytes == b"image"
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

    service = AnalysisService(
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
        image_bytes=b"image",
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

    service = AnalysisService(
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
                    "window_size": 48,
                    "top_k": 10,
                },
            }
        ),
        image_bytes=b"image",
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
            assert image_bytes == b"image"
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
                    quality_score=1.0,
                ),
                warnings=[],
            )

    service = AnalysisService(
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
                    "window_size": 48,
                    "top_k": 10,
                },
            }
        ),
        image_bytes=b"image",
    )

    assert response.status == "ok"
    assert response.query_source == "db_ohlcv_with_image_tail"
    assert response.input_pattern is not None
    assert response.input_pattern.extraction_method == "database_with_image_tail"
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

    class ForbiddenImageCandleExtractor(ImageCandleExtractor):
        def extract_candles(self, metadata, image_bytes, target_window_size):
            raise AssertionError("recent tail patch failure must not trigger full image fallback")

    service = AnalysisService(
        market_data=RecentLagMarketDataRepository(),
        image_shape_extractor=InsufficientImageShapeExtractor(),
        image_candle_extractor=ForbiddenImageCandleExtractor(),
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
                    "window_size": 48,
                    "top_k": 10,
                },
            }
        ),
        image_bytes=b"image",
    )

    assert response.status == "not_found"
    assert response.query_source == "db_ohlcv_with_image_tail"
    assert [warning.code for warning in response.warnings] == [
        "db_ohlcv_recent_lag",
        "image_tail_patch_failed",
    ]
    assert response.query is not None
    assert response.query.detected_candle_count == 48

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
                '"search_options":{"search_profile":"fixed_window","window_size":48,"top_k":10}}'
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

    service = AnalysisService(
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
                "window_size": 48,
                "top_k": 10,
            },
        }
    )

    response = service.search(request, image_bytes=b"image")

    assert response.status == "needs_clarification"
    assert response.missing_fields == ["image"]
    assert response.results == []
    assert response.warnings[-1].code == "low_image_quality"
    assert response.warnings[-1].message == "이미지 품질이 저조합니다. 다른 이미지를 선택해 주세요."


def test_unknown_image_candle_count_requests_image_reattachment() -> None:
    class UnknownCountImageShapeExtractor(ImageShapeExtractor):
        def extract_shape_points(self, metadata, image_bytes, target_window_size):
            return ImageShapeExtractionResult(
                points=[],
                quality=ImageExtractionQuality(candle_count_estimate=None),
                warnings=[],
            )

    class ForbiddenImageCandleExtractor(ImageCandleExtractor):
        def extract_candles(self, metadata, image_bytes, target_window_size):
            raise AssertionError("unknown count must not use a 48-candle fallback")

    service = AnalysisService(
        image_shape_extractor=UnknownCountImageShapeExtractor(),
        image_candle_extractor=ForbiddenImageCandleExtractor(),
    )
    request = AnalysisSearchRequest.model_validate(
        {
            "request_id": "req-unknown-image-count",
            "search_options": {
                "search_profile": "fixed_window",
                "top_k": 10,
            },
        }
    )
    metadata = ExtractedChartMetadata(
        symbol=None,
        interval=None,
        date_range=None,
        warnings=[],
    )

    response = service.query_preparation.prepare_image_fallback(
        request=request,
        metadata=metadata,
        image_bytes=b"image",
        source_warnings=[],
        db_lookup_attempted=False,
    )

    assert response.status == "needs_clarification"
    assert response.missing_fields == ["image"]
    assert response.warnings[-1].code == "image_candle_extraction_failed"
    assert (
        response.warnings[-1].message
        == "이미지로부터 차트 특징을 추출하지 못했습니다. 이미지를 다시 첨부해 주세요."
    )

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

    service = AnalysisService(image_shape_extractor=LowQualityImageShapeExtractor())
    metadata = ExtractedChartMetadata(
        symbol="BTCUSDT",
        interval=CandleInterval.ONE_HOUR,
        date_range=DateRange(
            start_time="2024-01-01T00:00:00+00:00",
            end_time="2024-01-03T00:00:00+00:00",
        ),
        warnings=[],
    )
    source_warnings = []

    feature = service.query_preparation.patch_recent_tail_from_image(
        metadata=metadata,
        query_candles=build_fixture_candles(
            symbol="BTCUSDT",
            interval=CandleInterval.ONE_HOUR,
            count=46,
        ),
        image_bytes=b"image",
        requested_window_size=48,
        missing_tail_intervals=2,
        source_warnings=source_warnings,
    )

    assert feature is None
    assert source_warnings[-1].code == "image_tail_patch_failed"
