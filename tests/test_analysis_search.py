from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.domain.enums import CandleInterval
from app.domain.models import CandleFeaturePoint, SearchOptions, WindowFeature
from app.features.chart_image import (
    ExtractedChartMetadata,
    ImageCandleExtractor,
    ImageExtractionQuality,
    ImageShapeExtractionResult,
    ImageShapeExtractor,
)
from app.main import create_app
from app.repositories.market_data import InMemoryMarketDataRepository, MarketDataRepository, build_fixture_candles
from app.schemas.analysis import AnalysisSearchRequest
from app.search.candidates import CandidateSearchRepository, FeatureTableNotFoundError, _feature_table_name
from app.services.analysis_service import AnalysisService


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
                "top_k": 3,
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
        "feature_version": "embedding_v1",
    }
    assert len(body["results"]) == 3
    assert body["results"][0]["rank"] == 1
    assert body["results"][0]["window"] == {
        "search_profile": "fixed_window",
        "window_size": 48,
    }
    assert 0 <= body["results"][0]["score"] <= 1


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
                "top_k": 3,
            },
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "invalid_request"
    assert body["warnings"][0]["code"] == "invalid_search_option"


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
                "top_k": 3,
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
                "top_k": 3,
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
    assert _feature_table_name(96) == "chart_window_feature_fixed_96"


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
                '"search_options":{"search_profile":"fixed_window","window_size":48,"top_k":3}}'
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

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["query"]["symbol"] == "BTCUSDT"
    assert body["query"]["interval"] == "1h"


def test_db_miss_can_fallback_to_image_extracted_candles() -> None:
    class EmptyMarketDataRepository(MarketDataRepository):
        def get_candles(self, symbol, interval, start_time, end_time):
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
                    "top_k": 3,
                },
            }
        ),
        image_bytes=b"image",
    )

    assert response.status == "ok"
    assert response.query_source == "image_extracted"
    assert [warning.code for warning in response.warnings][:2] == [
        "db_ohlcv_not_found",
        "image_extracted_fallback",
    ]
    assert response.results[0].scores.volume_pattern >= 0
    assert "volume and volatility weights disabled" in (response.results[0].explanation or "")


def test_db_miss_can_use_image_shape_points_without_fake_ohlcv() -> None:
    class EmptyMarketDataRepository(MarketDataRepository):
        def get_candles(self, symbol, interval, start_time, end_time):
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
                    "top_k": 3,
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
