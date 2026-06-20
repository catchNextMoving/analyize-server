from app.clients.openai_metadata import _metadata_from_payload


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
