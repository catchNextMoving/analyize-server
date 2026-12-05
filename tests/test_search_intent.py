import pytest
from pydantic import ValidationError

from app.application.search_options import _scope_missing_fields
from app.chart_interpretation.metadata.models import ExtractedChartMetadata
from app.contracts.search import AnalysisSearchRequest, SearchFilters
from app.search_intent.resolution import (
    HeuristicSearchIntentResolver,
    resolution_from_payload,
)
from app.shared.enums import (
    CandleInterval,
    MissingFieldCode,
    ProductForm,
)


@pytest.mark.parametrize(
    ("filter_values", "missing_value", "expected"),
    [
        (
            {"symbol_mode": "SAME_SYMBOL_ONLY"},
            {"symbol": None},
            MissingFieldCode.SYMBOL,
        ),
        (
            {"timeframe_mode": "EXACT_TIMEFRAME"},
            {"timeframe": None},
            MissingFieldCode.TIMEFRAME,
        ),
        (
            {"asset_scope": "SAME_ASSET_CLASS"},
            {"asset_class": None},
            MissingFieldCode.ASSET_CLASS,
        ),
        (
            {"instrument_type_scope": "SAME_INSTRUMENT_TYPE"},
            {"instrument_type": None},
            MissingFieldCode.INSTRUMENT_TYPE,
        ),
        (
            {"product_form_scope": "SAME_PRODUCT_FORM"},
            {"product_form": None},
            MissingFieldCode.PRODUCT_FORM,
        ),
    ],
)
def test_scope_missing_fields_uses_one_standard_policy(
    filter_values,
    missing_value,
    expected,
) -> None:
    scope_values = {
        "symbol": "BTCUSDT",
        "timeframe": CandleInterval.ONE_HOUR,
        "asset_class": "crypto",
        "instrument_type": "perpetual_future",
        "product_form": ProductForm.DERIVATIVE,
    }
    scope_values.update(missing_value)

    assert _scope_missing_fields(
        filters=SearchFilters.model_validate(filter_values),
        **scope_values,
    ) == [expected]


def test_heuristic_resolver_extracts_explicit_prompt_slots() -> None:
    request = AnalysisSearchRequest.model_validate(
        {
            "request_id": "req-intent",
            "prompt_text": "BTC 1시간봉에서 선물만 보고 ETH는 제외, 거래량 모양도 비슷한 구간",
            "search_options": {
                "search_profile": "fixed_window",
            },
        }
    )
    metadata = ExtractedChartMetadata(
        symbol=None, interval=None, date_range=None, warnings=[]
    )

    resolved = HeuristicSearchIntentResolver().resolve(request, metadata)

    assert resolved.metadata.symbol == "BTCUSDT"
    assert resolved.metadata.interval == CandleInterval.ONE_HOUR
    assert resolved.request.search_options.filters.market_types == ["USD_M_FUTURES"]
    assert resolved.request.search_options.filters.exclude_symbols == ["ETHUSDT"]
    assert resolved.request.search_options.rerank_weights.volume_pattern == 0.3


@pytest.mark.parametrize(
    "prompt",
    [
        "현물과 선물에서 비슷한 차트 찾아줘",
        "선물 및 현물",
        "현물·선물 둘 다",
        "선물 / 현물",
        "Find similar chart windows in spot and futures",
        "both futures and spot",
    ],
)
def test_explicit_market_list_keeps_both_markets_and_respects_structured_filters(
    prompt,
):
    metadata = ExtractedChartMetadata(
        symbol=None, interval=None, date_range=None, warnings=[]
    )
    for filters, expected in [
        ({}, ["SPOT", "USD_M_FUTURES"]),
        ({"market_types": ["SPOT"]}, ["SPOT"]),
    ]:
        request = AnalysisSearchRequest.model_validate(
            {
                "request_id": "markets",
                "prompt_text": prompt,
                "search_options": {"filters": filters},
            }
        )
        result = HeuristicSearchIntentResolver().resolve(request, metadata)
        assert result.warnings == []
        assert result.request.search_options.filters.market_types == expected


@pytest.mark.parametrize(
    ("prompt", "filename", "declared", "expected", "excluded"),
    [
        ("ETHUSDT 제외", "chart.png", None, None, ["ETHUSDT"]),
        ("BTCUSDT와 ETHUSDT 제외", None, None, None, ["BTCUSDT", "ETHUSDT"]),
        (
            "1INCHUSDT, C98USDT, WUSDT 제외",
            None,
            None,
            None,
            ["1INCHUSDT", "C98USDT", "WUSDT"],
        ),
        (
            "SOLUSDT 차트, 비트코인 및 이더리움 제외",
            None,
            None,
            "SOLUSDT",
            ["BTCUSDT", "ETHUSDT"],
        ),
        (
            "BTCUSDT 차트, ETHUSDT와 BTCUSDT 제외",
            None,
            None,
            "BTCUSDT",
            ["BTCUSDT", "ETHUSDT"],
        ),
        ("BTC and ETH 제외", "KAVAUSDT.png", None, "KAVAUSDT", ["BTCUSDT", "ETHUSDT"]),
        (
            "ETHUSDT 제외, 1INCHUSDT/C98USDT는 빼고",
            None,
            None,
            None,
            ["1INCHUSDT", "C98USDT", "ETHUSDT"],
        ),
        ("BTC는 빼고", None, None, None, ["BTCUSDT"]),
        ("ETHUSDT 제외", "KAVAUSDT-1h.png", None, "KAVAUSDT", ["ETHUSDT"]),
        ("BTCUSDT는 제외, ETHUSDT 차트", None, None, "ETHUSDT", ["BTCUSDT"]),
        ("이더리움은 제외, 비트코인 차트", None, None, "BTCUSDT", ["ETHUSDT"]),
        ("이더리움도 제외", "AVAXUSDT-1d.png", None, "AVAXUSDT", ["ETHUSDT"]),
        ("BTCUSDT 차트, BTCUSDT는 제외", None, None, "BTCUSDT", ["BTCUSDT"]),
        ("ETHUSDT 제외", "BTCUSDT.png", "ETHUSDT", "ETHUSDT", ["ETHUSDT"]),
    ],
)
def test_candidate_exclusions_never_supply_the_source_symbol(
    prompt, filename, declared, expected, excluded
):
    from app.chart_interpretation.metadata.chart_metadata import ChartMetadataExtractor

    request = AnalysisSearchRequest(
        request_id="excluded-source", prompt_text=prompt, symbol=declared
    )
    metadata = ChartMetadataExtractor().extract(request, image_filename=filename)
    result = HeuristicSearchIntentResolver().resolve(request, metadata)
    assert result.metadata.symbol == expected
    assert result.request.search_options.filters.exclude_symbols == excluded
    assert result.warnings == []


@pytest.mark.parametrize(
    "symbol", ["1INCHUSDT", "1000LUNCUSDT", "LUNA2USDT", "C98USDT", "WUSDT"]
)
def test_explicit_alphanumeric_pair_can_identify_source_or_exclude_candidate(symbol):
    metadata = ExtractedChartMetadata(
        symbol=None, interval=None, date_range=None, warnings=[]
    )
    resolver = HeuristicSearchIntentResolver()
    source = resolver.resolve(
        AnalysisSearchRequest(
            request_id="source", prompt_text=symbol.lower() + " 차트"
        ),
        metadata,
    )
    omitted = resolver.resolve(
        AnalysisSearchRequest(request_id="exclude", prompt_text=symbol + " 제외"),
        metadata,
    )
    assert source.metadata.symbol == symbol and not source.warnings
    assert omitted.metadata.symbol is None and not omitted.warnings
    assert omitted.request.search_options.filters.exclude_symbols == [symbol]


def test_heuristic_resolver_extracts_short_interval_hint() -> None:
    request = AnalysisSearchRequest.model_validate(
        {
            "request_id": "req-short-interval",
            "prompt_text": "BTCUSDT 15분봉과 비슷한 구간",
        }
    )
    metadata = ExtractedChartMetadata(
        symbol=None, interval=None, date_range=None, warnings=[]
    )

    resolved = HeuristicSearchIntentResolver().resolve(request, metadata)

    assert resolved.metadata.interval == CandleInterval.FIFTEEN_MINUTES


def test_heuristic_resolver_warns_instead_of_guessing_volume_spike_condition() -> None:
    request = AnalysisSearchRequest.model_validate(
        {
            "request_id": "req-spike-intent",
            "prompt_text": "BTCUSDT 1h에서 마지막에 거래량이 터지면서 비슷하게 오른 구간",
            "search_options": {
                "search_profile": "fixed_window",
            },
        }
    )
    metadata = ExtractedChartMetadata(
        symbol=None, interval=None, date_range=None, warnings=[]
    )

    resolved = HeuristicSearchIntentResolver().resolve(request, metadata)

    assert resolved.metadata.symbol == "BTCUSDT"
    assert resolved.metadata.interval == CandleInterval.ONE_HOUR
    assert resolved.request.search_options == request.search_options
    assert resolved.warnings[0].code == "account_tier_restricted"


def test_intent_payload_merges_supported_filters_and_weights() -> None:
    request = AnalysisSearchRequest.model_validate(
        {
            "request_id": "req-payload",
            "search_options": {
                "search_profile": "fixed_window",
            },
        }
    )
    metadata = ExtractedChartMetadata(
        symbol=None, interval=None, date_range=None, warnings=[]
    )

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
    metadata = ExtractedChartMetadata(
        symbol=None, interval=None, date_range=None, warnings=[]
    )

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
            },
        }
    )
    metadata = ExtractedChartMetadata(
        symbol=None, interval=None, date_range=None, warnings=[]
    )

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
    assert "window_size" not in resolved.request.search_options.model_dump()
    assert resolved.request.search_options.filters.min_avg_quote_volume is None
    assert resolved.warnings[0].code == "low_search_intent_confidence"


def test_intent_payload_cannot_bypass_top_k_validation() -> None:
    request = AnalysisSearchRequest.model_validate(
        {"request_id": "req-invalid-provider-top-k"}
    )
    metadata = ExtractedChartMetadata(
        symbol=None, interval=None, date_range=None, warnings=[]
    )

    with pytest.raises(ValidationError, match="10, 20 or 30"):
        resolution_from_payload(
            request=request,
            metadata=metadata,
            payload={
                "search_options": {"top_k": -5},
                "confidence": 0.9,
            },
        )


@pytest.mark.parametrize(
    "prompt",
    [
        "",
        "   ",
        "BTCUSDT 1h",
        "BTC 1시간봉",
        "ETHUSDT 15분봉",
        "BTCUSDT 2024-01-01 ~ 2024-01-03 4h",
        "이 차트와 비슷한 구간 찾아줘",
        "비슷한차트찾아줘",
        "Find historically similar chart windows.",
        "Please find similar patterns.",
        "BTC 1시간봉에서 선물만 보고 ETH는 제외, 거래량 모양도 비슷한 구간",
        "BTCUSDT 1h ETHUSDT 제외",
        "BTCUSDT 3일봉",
    ],
)
def test_supported_local_prompts_have_no_unsupported_warning(prompt):
    metadata = ExtractedChartMetadata(
        symbol=None, interval=None, date_range=None, warnings=[]
    )
    request = AnalysisSearchRequest(request_id="supported-prompt", prompt_text=prompt)
    result = HeuristicSearchIntentResolver().resolve(request, metadata)
    assert result.warnings == []


@pytest.mark.parametrize(
    "prompt",
    [
        "RSI가 30 아래였다가 올라온 구간",
        "BTCUSDT 1h에서 마지막에 거래량이 터지면서 비슷하게 오른 구간",
        "ETH 4h RSI < 30 AND MACD 골든크로스",
        "Find a double bottom followed by a 20% rally",
        "앞으로 3일 안에 10% 오를 차트",
        "뉴스 발표 이후 오른 경우만",
        "거래량이 평균의 5배 이상",
        "거래량은 무시하고 꼬리가 긴 구간",
        "BTC 1h 말고 4h",
        "BTCUSDT만",
        "선물 제외",
        "futures 제외",
        "spot only and futures only",
        "현물과 선물, 마지막에 거래량이 터지는 경우",
        "2024-02-31부터 2024-03-05까지",
        "2024-04-01 ~ 2024-03-01",
        "BTCUSDT 25m",
        "BTCUSDT 11시간봉",
        "거래량 모양과 RSI 30 이하",
        "profit >= 10",
        "새로운미지원조건을충족해줘",
    ],
)
def test_unhandled_text_warns_and_never_guesses_filters_or_weights(prompt):
    metadata = ExtractedChartMetadata(
        symbol=None, interval=None, date_range=None, warnings=[]
    )
    request = AnalysisSearchRequest.model_validate(
        {
            "request_id": "unsupported-prompt",
            "prompt_text": prompt,
            "search_options": {
                "search_profile": "fixed_window",
                "filters": {"min_volume_spike_ratio": 3.5, "market_types": ["SPOT"]},
            },
        }
    )
    result = HeuristicSearchIntentResolver().resolve(request, metadata)
    assert [warning.code for warning in result.warnings] == ["account_tier_restricted"]
    assert result.warnings[0].message == (
        "무료 계정에서는 복잡한 자연어 검색 조건을 이용할 수 없어 해당 조건은 검색에 반영되지 않았습니다."
    )
    assert result.request.search_options == request.search_options
    assert (
        result.request.search_options.model_fields_set
        == request.search_options.model_fields_set
    )
    assert (
        result.request.search_options.filters.model_fields_set
        == request.search_options.filters.model_fields_set
    )
    assert prompt not in result.warnings[0].message


@pytest.mark.parametrize("prompt", ["BTC 25m", "BTC 11시간봉", "BTC 24h"])
def test_unsupported_interval_is_not_partially_parsed(prompt):
    result = HeuristicSearchIntentResolver().resolve(
        AnalysisSearchRequest(request_id="invalid-interval", prompt_text=prompt),
        ExtractedChartMetadata(
            symbol=None, interval=None, date_range=None, warnings=[]
        ),
    )
    assert result.metadata.interval is None
    assert result.warnings[0].code == "account_tier_restricted"


def test_existing_supported_quote_symbol_exclusion_is_not_duplicated():
    result = HeuristicSearchIntentResolver().resolve(
        AnalysisSearchRequest(
            request_id="exclude", prompt_text="BTCUSDT 1h ETHUSDT 제외"
        ),
        ExtractedChartMetadata(
            symbol=None, interval=None, date_range=None, warnings=[]
        ),
    )
    assert result.request.search_options.filters.exclude_symbols == ["ETHUSDT"]


def test_malformed_prompt_date_is_not_a_metadata_runtime_failure():
    from app.chart_interpretation.metadata.chart_metadata import ChartMetadataExtractor

    request = AnalysisSearchRequest(
        request_id="invalid-date",
        prompt_text="BTCUSDT 1h 2024-02-31 ~ 2024-03-05",
    )
    metadata = ChartMetadataExtractor().extract(request)
    assert metadata.date_range is None
    assert (
        HeuristicSearchIntentResolver().resolve(request, metadata).warnings[0].code
        == "account_tier_restricted"
    )
