from app.clients.openai_metadata import OpenAIChartMetadataExtractor, _metadata_from_payload
from app.schemas.analysis import AnalysisSearchRequest


def test_metadata_from_payload_parses_structured_output() -> None:
    metadata = _metadata_from_payload(
        {
            "symbol": "btcusdt",
            "exchange": "Binance",
            "interval": "1h",
            "visible_start_time": "2024-01-01T00:00:00Z",
            "visible_end_time": "2024-01-03T00:00:00Z",
            "chart_type": "candlestick",
            "confidence": 0.92,
            "uncertain_fields": ["exchange"],
        }
    )

    assert metadata.symbol == "BTCUSDT"
    assert metadata.exchange == "Binance"
    assert metadata.interval == "1h"
    assert metadata.date_range is not None
    assert metadata.date_range.start_time.isoformat() == "2024-01-01T00:00:00+00:00"
    assert metadata.date_range.end_time.isoformat() == "2024-01-03T00:00:00+00:00"
    assert metadata.chart_type == "candlestick"
    assert metadata.confidence == 0.92
    assert metadata.uncertain_fields == ("exchange",)


def test_metadata_from_payload_does_not_guess_invalid_values() -> None:
    metadata = _metadata_from_payload(
        {
            "symbol": None,
            "exchange": None,
            "interval": "2h",
            "visible_start_time": "not-a-date",
            "visible_end_time": None,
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


def test_openai_extractor_ignores_low_confidence_required_fields() -> None:
    class FakeOpenAIExtractor(OpenAIChartMetadataExtractor):
        def _request_metadata(self, image_bytes, image_filename):
            return {
                "symbol": "BTCUSDT",
                "exchange": "Binance",
                "interval": "1h",
                "visible_start_time": "2024-01-01T00:00:00Z",
                "visible_end_time": "2024-01-03T00:00:00Z",
                "chart_type": "candlestick",
                "confidence": 0.4,
                "uncertain_fields": [],
            }

    metadata = FakeOpenAIExtractor(
        api_key="test",
        model="test",
        confidence_threshold=0.65,
    ).extract(
        AnalysisSearchRequest.model_validate({"request_id": "req-low-confidence"}),
        image_bytes=b"image",
    )

    assert metadata.missing_fields == ["symbol", "interval", "date_range"]
    assert metadata.warnings[-1].code == "low_metadata_confidence"


def test_openai_extractor_ignores_uncertain_required_fields_and_warns_partial_date_range() -> None:
    class FakeOpenAIExtractor(OpenAIChartMetadataExtractor):
        def _request_metadata(self, image_bytes, image_filename):
            return {
                "symbol": "BTCUSDT",
                "exchange": "Binance",
                "interval": "1h",
                "visible_start_time": "2024-01-01T00:00:00Z",
                "visible_end_time": None,
                "chart_type": "candlestick",
                "confidence": 0.9,
                "uncertain_fields": ["symbol", "interval"],
            }

    metadata = FakeOpenAIExtractor(api_key="test", model="test").extract(
        AnalysisSearchRequest.model_validate({"request_id": "req-uncertain"}),
        image_bytes=b"image",
    )

    assert metadata.missing_fields == ["symbol", "interval", "date_range"]
    assert [warning.code for warning in metadata.warnings] == [
        "partial_date_range",
        "missing_chart_metadata",
    ]
