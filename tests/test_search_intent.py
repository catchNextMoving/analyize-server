import pytest
from pydantic import ValidationError

from app.domain.enums import CandleInterval
from app.features.chart_image import ExtractedChartMetadata
from app.features.search_intent import HeuristicSearchIntentResolver, resolution_from_payload
from app.schemas.analysis import AnalysisSearchRequest


def test_heuristic_resolver_extracts_explicit_prompt_slots() -> None:
    request = AnalysisSearchRequest.model_validate(
        {
            "request_id": "req-intent",
            "prompt_text": "BTC 1시간봉에서 선물만 보고 ETH는 제외, 거래량 모양도 비슷한 구간",
            "search_options": {
                "search_profile": "fixed_window",
                "window_size": 48,
            },
        }
    )
    metadata = ExtractedChartMetadata(symbol=None, interval=None, date_range=None, warnings=[])

    resolved = HeuristicSearchIntentResolver().resolve(request, metadata)

    assert resolved.metadata.symbol == "BTCUSDT"
    assert resolved.metadata.interval == CandleInterval.ONE_HOUR
    assert resolved.request.search_options.filters.market_types == ["USD_M_FUTURES"]
    assert resolved.request.search_options.filters.exclude_symbols == ["ETHUSDT"]
    assert resolved.request.search_options.rerank_weights.volume_pattern == 0.3


def test_heuristic_resolver_extracts_short_interval_hint() -> None:
    request = AnalysisSearchRequest.model_validate(
        {
            "request_id": "req-short-interval",
            "prompt_text": "BTCUSDT 15분봉과 비슷한 구간",
        }
    )
    metadata = ExtractedChartMetadata(symbol=None, interval=None, date_range=None, warnings=[])

    resolved = HeuristicSearchIntentResolver().resolve(request, metadata)

    assert resolved.metadata.interval == CandleInterval.FIFTEEN_MINUTES


def test_heuristic_resolver_maps_qualitative_volume_spike_intent() -> None:
    request = AnalysisSearchRequest.model_validate(
        {
            "request_id": "req-spike-intent",
            "prompt_text": "BTCUSDT 1h에서 마지막에 거래량이 터지면서 비슷하게 오른 구간",
            "search_options": {
                "search_profile": "fixed_window",
                "window_size": 48,
            },
        }
    )
    metadata = ExtractedChartMetadata(symbol=None, interval=None, date_range=None, warnings=[])

    resolved = HeuristicSearchIntentResolver().resolve(request, metadata)

    assert resolved.metadata.symbol == "BTCUSDT"
    assert resolved.metadata.interval == CandleInterval.ONE_HOUR
    assert resolved.request.search_options.filters.min_volume_spike_ratio == 2.0
    assert resolved.request.search_options.rerank_weights.price_shape == 0.4
    assert resolved.request.search_options.rerank_weights.volume_pattern == 0.3


def test_intent_payload_merges_supported_filters_and_weights() -> None:
    request = AnalysisSearchRequest.model_validate(
        {
            "request_id": "req-payload",
            "search_options": {
                "search_profile": "fixed_window",
                "window_size": 48,
            },
        }
    )
    metadata = ExtractedChartMetadata(symbol=None, interval=None, date_range=None, warnings=[])

    resolved = resolution_from_payload(
        request=request,
        metadata=metadata,
        payload={
            "metadata_overrides": {
                "symbol": "eth",
                "interval": "4h",
                "date_range": None,
            },
            "search_options": {
                "search_profile": "fixed_window",
                "window_size": 24,
                "top_k": 20,
            },
            "filters": {
                "market_types": ["USD_M_FUTURES"],
                "exclude_symbols": ["BTC"],
                "start_time_from": "2025-01-01T00:00:00+00:00",
                "end_time_to": None,
                "min_avg_quote_volume": 1000,
                "min_max_quote_volume": 5000,
                "min_total_quote_volume": 10000,
                "min_volume_spike_ratio": 2.0,
            },
            "rerank_weights": {
                "price_shape": 0.4,
                "candle_shape": 0.2,
                "wick": 0.2,
                "volume_pattern": 0.25,
                "volatility": 0.1,
            },
            "unsupported_conditions": [],
            "confidence": 0.9,
        },
    )

    filters = resolved.request.search_options.filters
    assert resolved.metadata.symbol == "ETHUSDT"
    assert resolved.metadata.interval == CandleInterval.FOUR_HOURS
    assert filters.market_types == ["USD_M_FUTURES"]
    assert filters.exclude_symbols == ["BTCUSDT"]
    assert filters.min_avg_quote_volume == 1000
    assert filters.min_max_quote_volume == 5000
    assert filters.min_total_quote_volume == 10000
    assert filters.min_volume_spike_ratio == 2.0
    assert resolved.request.search_options.rerank_weights.price_shape == 0.4
    assert resolved.request.search_options.rerank_weights.volume_pattern == 0.25


def test_intent_payload_accepts_short_interval_override() -> None:
    request = AnalysisSearchRequest.model_validate({"request_id": "req-short-payload"})
    metadata = ExtractedChartMetadata(symbol=None, interval=None, date_range=None, warnings=[])

    resolved = resolution_from_payload(
        request=request,
        metadata=metadata,
        payload={
            "metadata_overrides": {
                "symbol": "BTCUSDT",
                "interval": "30m",
                "date_range": None,
            },
            "confidence": 0.9,
        },
    )

    assert resolved.metadata.interval == CandleInterval.THIRTY_MINUTES


def test_intent_payload_low_confidence_does_not_change_request() -> None:
    request = AnalysisSearchRequest.model_validate(
        {
            "request_id": "req-low-intent",
            "search_options": {
                "search_profile": "fixed_window",
                "window_size": 48,
            },
        }
    )
    metadata = ExtractedChartMetadata(symbol=None, interval=None, date_range=None, warnings=[])

    resolved = resolution_from_payload(
        request=request,
        metadata=metadata,
        payload={
            "metadata_overrides": {
                "symbol": "BTCUSDT",
                "interval": "1h",
                "date_range": None,
            },
            "search_options": {
                "search_profile": "fixed_window",
                "window_size": 24,
                "top_k": 20,
            },
            "filters": {
                "market_types": ["USD_M_FUTURES"],
                "exclude_symbols": [],
                "start_time_from": None,
                "end_time_to": None,
                "min_avg_quote_volume": 1000,
                "min_max_quote_volume": None,
                "min_total_quote_volume": None,
                "min_volume_spike_ratio": None,
            },
            "rerank_weights": {
                "price_shape": 0.4,
                "candle_shape": 0.2,
                "wick": 0.2,
                "volume_pattern": 0.25,
                "volatility": 0.1,
            },
            "unsupported_conditions": [],
            "confidence": 0.2,
        },
    )

    assert resolved.metadata.symbol is None
    assert resolved.request.search_options.window_size == 48
    assert resolved.request.search_options.filters.min_avg_quote_volume is None
    assert resolved.warnings[0].code == "low_search_intent_confidence"


def test_intent_payload_cannot_bypass_top_k_validation() -> None:
    request = AnalysisSearchRequest.model_validate({"request_id": "req-invalid-provider-top-k"})
    metadata = ExtractedChartMetadata(symbol=None, interval=None, date_range=None, warnings=[])

    with pytest.raises(ValidationError, match="10, 20 or 30"):
        resolution_from_payload(
            request=request,
            metadata=metadata,
            payload={
                "search_options": {"top_k": -5},
                "confidence": 0.9,
            },
        )
