from app.chart_interpretation.adapters.openai_metadata import (
    OpenAIChartMetadataExtractor,
    _metadata_from_payload,
)
from app.contracts.search import AnalysisSearchRequest


def test_metadata_from_payload_parses_structured_output() -> None:
    metadata = _metadata_from_payload(
        {
            "instrument_name": "Bitcoin",
            "symbol": "btcusdt",
            "asset_class": "crypto",
            "instrument_type": "perpetual",
            "exchange": "Binance",
            "interval": "1h",
            "visible_start_time": "2024-01-01T00:00:00Z",
            "visible_end_time": "2024-01-03T00:00:00Z",
            "visible_time_ticks": ["2024-01-01", "2024-01-02", "2024-01-03"],
            "date_range_is_inferred": False,
            "date_range_inference_reason": None,
            "chart_type": "candlestick",
            "confidence": 0.92,
            "uncertain_fields": ["exchange"],
        }
    )

    assert metadata.symbol == "BTCUSDT"
    assert metadata.instrument_name == "Bitcoin"
    assert metadata.asset_class == "crypto"
    assert metadata.instrument_type == "perpetual"
    assert metadata.exchange == "Binance"
    assert metadata.interval == "1h"
    assert metadata.date_range is not None
    assert metadata.date_range.start_time.isoformat() == "2024-01-01T00:00:00+00:00"
    assert metadata.date_range.end_time.isoformat() == "2024-01-03T00:00:00+00:00"
    assert metadata.chart_type == "candlestick"
    assert metadata.confidence == 0.92
    assert metadata.uncertain_fields == ("exchange",)
    assert metadata.visible_time_ticks == ("2024-01-01", "2024-01-02", "2024-01-03")
    assert metadata.date_range_is_inferred is False


def test_metadata_from_payload_accepts_short_interval() -> None:
    metadata = _metadata_from_payload(
        {
            "symbol": "BTCUSDT",
            "interval": "5m",
            "visible_start_time": None,
            "visible_end_time": None,
            "confidence": 0.9,
        }
    )

    assert metadata.interval == "5m"


def test_metadata_from_payload_does_not_guess_invalid_values() -> None:
    metadata = _metadata_from_payload(
        {
            "symbol": None,
            "exchange": None,
            "interval": "2h",
            "visible_start_time": "not-a-date",
            "visible_end_time": None,
            "visible_time_ticks": "not-a-list",
            "date_range_is_inferred": True,
            "date_range_inference_reason": "",
            "chart_type": None,
            "confidence": 10,
            "uncertain_fields": "symbol",
        }
    )

    assert metadata.symbol is None
    assert metadata.interval is None
    assert metadata.date_range is None
    assert metadata.confidence == 1.0
    assert metadata.uncertain_fields == ()
    assert metadata.visible_time_ticks == ()


def test_openai_extractor_ignores_low_confidence_required_fields() -> None:
    class FakeOpenAIExtractor(OpenAIChartMetadataExtractor):
        def _request_metadata(self, image_bytes, image_filename):
            return {
                "symbol": "BTCUSDT",
                "exchange": "Binance",
                "interval": "1h",
                "visible_start_time": "2024-01-01T00:00:00Z",
                "visible_end_time": "2024-01-03T00:00:00Z",
                "visible_time_ticks": [],
                "date_range_is_inferred": False,
                "date_range_inference_reason": None,
                "chart_type": "candlestick",
                "confidence": 0.4,
                "uncertain_fields": [],
            }

    metadata = FakeOpenAIExtractor(
        api_key="test",
        model="test",
        confidence_threshold=0.65,
    ).extract(
        AnalysisSearchRequest.model_validate(
            {"account_tier": "PAID", "request_id": "req-low-confidence"}
        ),
        image_bytes=b"image",
    )

    assert metadata.missing_fields == ["symbol", "interval", "date_range"]
    assert metadata.warnings[-1].code == "low_metadata_confidence"


def test_openai_extractor_ignores_uncertain_required_fields_and_warns_partial_date_range() -> (
    None
):
    class FakeOpenAIExtractor(OpenAIChartMetadataExtractor):
        def _request_metadata(self, image_bytes, image_filename):
            return {
                "symbol": "BTCUSDT",
                "exchange": "Binance",
                "interval": "1h",
                "visible_start_time": "2024-01-01T00:00:00Z",
                "visible_end_time": None,
                "visible_time_ticks": ["2024-01-01"],
                "date_range_is_inferred": False,
                "date_range_inference_reason": None,
                "chart_type": "candlestick",
                "confidence": 0.9,
                "uncertain_fields": ["symbol", "interval"],
            }

    metadata = FakeOpenAIExtractor(api_key="test", model="test").extract(
        AnalysisSearchRequest.model_validate(
            {"account_tier": "PAID", "request_id": "req-uncertain"}
        ),
        image_bytes=b"image",
    )

    assert metadata.missing_fields == ["symbol", "interval", "date_range"]
    assert [warning.code for warning in metadata.warnings] == [
        "partial_date_range",
        "missing_chart_metadata",
    ]


def test_openai_extractor_rejects_date_range_when_visible_edges_are_uncertain() -> None:
    class FakeOpenAIExtractor(OpenAIChartMetadataExtractor):
        def _request_metadata(self, image_bytes, image_filename):
            return {
                "symbol": "GUAUSDT",
                "exchange": "Binance",
                "interval": "1d",
                "visible_start_time": "2026-04-12T09:00:00Z",
                "visible_end_time": "2026-06-21T09:00:00Z",
                "visible_time_ticks": ["2026-05-10 09:00", "2026-06-07 09:00"],
                "date_range_is_inferred": True,
                "date_range_inference_reason": "Estimated from visible 1D interval and x-axis ticks.",
                "chart_type": "candlestick",
                "confidence": 0.9,
                "uncertain_fields": ["visible_start_time", "visible_end_time"],
            }

    metadata = FakeOpenAIExtractor(api_key="test", model="test").extract(
        AnalysisSearchRequest.model_validate(
            {"account_tier": "PAID", "request_id": "req-inferred-date"}
        ),
        image_bytes=b"image",
    )

    assert metadata.missing_fields == ["date_range"]
    assert metadata.symbol == "GUAUSDT"
    assert metadata.interval == "1d"
    assert metadata.date_range is None
    assert metadata.date_range_is_inferred is True
    assert metadata.visible_time_ticks == ("2026-05-10 09:00", "2026-06-07 09:00")


def test_openai_extractor_allows_confident_inferred_date_range_from_visible_ticks() -> (
    None
):
    class FakeOpenAIExtractor(OpenAIChartMetadataExtractor):
        def _request_metadata(self, image_bytes, image_filename):
            return {
                "symbol": "GUAUSDT",
                "exchange": "Binance",
                "interval": "1d",
                "visible_start_time": "2026-04-12T09:00:00Z",
                "visible_end_time": "2026-06-21T09:00:00Z",
                "visible_time_ticks": ["2026-05-10 09:00", "2026-06-07 09:00"],
                "date_range_is_inferred": True,
                "date_range_inference_reason": "Estimated from visible 1D interval and x-axis ticks.",
                "chart_type": "candlestick",
                "confidence": 0.9,
                "uncertain_fields": [],
            }

    metadata = FakeOpenAIExtractor(api_key="test", model="test").extract(
        AnalysisSearchRequest.model_validate(
            {"account_tier": "PAID", "request_id": "req-confident-inferred-date"}
        ),
        image_bytes=b"image",
    )

    assert metadata.missing_fields == []
    assert metadata.symbol == "GUAUSDT"
    assert metadata.interval == "1d"
    assert metadata.date_range is not None
    assert metadata.date_range_is_inferred is True
