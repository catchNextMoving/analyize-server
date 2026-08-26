import re
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, TypeVar

from pydantic import BaseModel

from app.domain.enums import CandleInterval, SearchProfile, WarningCode
from app.features.chart_metadata import ExtractedChartMetadata
from app.schemas.analysis import (
    AnalysisSearchRequest,
    DateRange,
    RerankWeights,
    SearchFilters,
    SearchOptionRequest,
    WarningMessage,
)

ModelT = TypeVar("ModelT", bound=BaseModel)


def _validated_update(model: ModelT, update: dict[str, Any]) -> ModelT:
    payload = model.model_dump(mode="python")
    payload.update(update)
    validated = type(model).model_validate(payload)
    object.__setattr__(
        validated, "__pydantic_fields_set__", model.model_fields_set | update.keys()
    )
    return validated


@dataclass(frozen=True)
class SearchIntentResolution:
    request: AnalysisSearchRequest
    metadata: ExtractedChartMetadata
    warnings: list[WarningMessage]


class SearchIntentResolver:
    def resolve(
        self,
        request: AnalysisSearchRequest,
        metadata: ExtractedChartMetadata,
    ) -> SearchIntentResolution:
        return SearchIntentResolution(request=request, metadata=metadata, warnings=[])


class HeuristicSearchIntentResolver(SearchIntentResolver):
    """Small, deterministic resolver for explicit slots only.

    This is not a general natural-language understanding layer. It handles
    low-risk explicit hints while the OpenAI resolver handles richer market
    intent through structured output.
    """

    def resolve(
        self,
        request: AnalysisSearchRequest,
        metadata: ExtractedChartMetadata,
    ) -> SearchIntentResolution:
        prompt = request.prompt_text or ""
        if not prompt.strip():
            return SearchIntentResolution(
                request=request, metadata=metadata, warnings=[]
            )

        resolved_metadata = _metadata_with_prompt_hints(metadata, prompt)
        resolved_options = _options_with_prompt_hints(request.search_options, prompt)
        return SearchIntentResolution(
            request=_validated_update(request, {"search_options": resolved_options}),
            metadata=resolved_metadata,
            warnings=[],
        )


def resolution_from_payload(
    request: AnalysisSearchRequest,
    metadata: ExtractedChartMetadata,
    payload: dict[str, Any],
    confidence_threshold: float = 0.65,
) -> SearchIntentResolution:
    confidence = _optional_float(payload.get("confidence"))
    warnings: list[WarningMessage] = []
    if confidence is not None and confidence < confidence_threshold:
        warnings.append(
            WarningMessage(
                code=WarningCode.LOW_SEARCH_INTENT_CONFIDENCE,
                message=f"search intent confidence is low: {confidence:.2f}",
            )
        )
        return SearchIntentResolution(
            request=request, metadata=metadata, warnings=warnings
        )

    unsupported = payload.get("unsupported_conditions") or []
    if isinstance(unsupported, list) and unsupported:
        warnings.append(
            WarningMessage(
                code=WarningCode.UNSUPPORTED_SEARCH_INTENT,
                message="unsupported search intent conditions: "
                + ", ".join(str(item) for item in unsupported),
            )
        )

    resolved_metadata = _merge_metadata_payload(
        metadata, payload.get("metadata_overrides") or {}
    )
    resolved_options = _merge_search_options_payload(request.search_options, payload)
    return SearchIntentResolution(
        request=_validated_update(request, {"search_options": resolved_options}),
        metadata=resolved_metadata,
        warnings=warnings,
    )


def _metadata_with_prompt_hints(
    metadata: ExtractedChartMetadata,
    prompt: str,
) -> ExtractedChartMetadata:
    symbol = metadata.symbol or _extract_symbol_hint(prompt)
    interval = metadata.interval or _extract_interval_hint(prompt)
    return replace(metadata, symbol=symbol, interval=interval)


def _options_with_prompt_hints(
    options: SearchOptionRequest,
    prompt: str,
) -> SearchOptionRequest:
    filters = options.filters
    market_types = list(filters.market_types)
    if not market_types:
        market_types = _extract_market_types(prompt)

    exclude_symbols = sorted(
        {*filters.exclude_symbols, *_extract_excluded_symbols(prompt)}
    )
    min_volume_spike_ratio = (
        filters.min_volume_spike_ratio
        if filters.min_volume_spike_ratio is not None
        else _volume_spike_floor_from_prompt(prompt)
    )
    updated_filters = _validated_update(
        filters,
        update={
            "market_types": market_types,
            "exclude_symbols": exclude_symbols,
            "min_volume_spike_ratio": min_volume_spike_ratio,
        },
    )

    rerank_weights = options.rerank_weights
    if "rerank_weights" not in options.model_fields_set:
        rerank_weights = _boost_weights_from_prompt(rerank_weights, prompt)

    return _validated_update(
        options,
        update={
            "filters": updated_filters,
            "rerank_weights": rerank_weights,
        },
    )


def _merge_metadata_payload(
    metadata: ExtractedChartMetadata,
    payload: dict[str, Any],
) -> ExtractedChartMetadata:
    if not isinstance(payload, dict):
        return metadata
    symbol = metadata.symbol or _normalize_symbol(payload.get("symbol"))
    interval = metadata.interval or _parse_interval(payload.get("interval"))
    date_range = metadata.date_range or _parse_date_range(payload.get("date_range"))
    return replace(metadata, symbol=symbol, interval=interval, date_range=date_range)


def _merge_search_options_payload(
    options: SearchOptionRequest,
    payload: dict[str, Any],
) -> SearchOptionRequest:
    option_payload = payload.get("search_options") or {}
    filters_payload = payload.get("filters") or {}
    weights_payload = payload.get("rerank_weights") or {}
    filters = _merge_filters_payload(options.filters, filters_payload)
    weights = options.rerank_weights
    if "rerank_weights" not in options.model_fields_set:
        weights = _merge_weights_payload(weights, weights_payload)

    update: dict[str, Any] = {
        "filters": filters,
        "rerank_weights": weights,
    }
    if options.search_profile is None:
        profile = _parse_search_profile(option_payload.get("search_profile"))
        if profile is not None:
            update["search_profile"] = profile
    if "top_k" not in options.model_fields_set:
        top_k = _optional_int(option_payload.get("top_k"))
        if top_k is not None:
            update["top_k"] = top_k
    return _validated_update(options, update=update)


def _merge_filters_payload(
    filters: SearchFilters, payload: dict[str, Any]
) -> SearchFilters:
    if not isinstance(payload, dict):
        return filters

    market_types = filters.market_types or _string_list(payload.get("market_types"))
    exclude_symbols = sorted(
        {*filters.exclude_symbols, *_normalize_symbols(payload.get("exclude_symbols"))}
    )
    update: dict[str, Any] = {
        "market_types": market_types,
        "exclude_symbols": exclude_symbols,
    }
    for field in (
        "min_avg_quote_volume",
        "min_max_quote_volume",
        "min_total_quote_volume",
        "min_volume_spike_ratio",
    ):
        if getattr(filters, field) is None:
            value = _optional_float(payload.get(field))
            if value is not None:
                update[field] = value
    for field in ("start_time_from", "end_time_to"):
        if getattr(filters, field) is None:
            value = _parse_datetime(payload.get(field))
            if value is not None:
                update[field] = value
    return _validated_update(filters, update)


def _merge_weights_payload(
    weights: RerankWeights, payload: dict[str, Any]
) -> RerankWeights:
    if not isinstance(payload, dict):
        return weights
    update = {}
    for field in (
        "price_shape",
        "candle_shape",
        "wick",
        "volume_pattern",
        "volatility",
    ):
        value = _optional_float(payload.get(field))
        if value is not None:
            update[field] = max(0.0, value)
    return _validated_update(weights, update)


def _extract_symbol_hint(prompt: str) -> str | None:
    upper = prompt.upper()
    match = re.search(r"(?<![A-Z0-9])([A-Z]{2,12}USDT)(?![A-Z0-9])", upper)
    if match:
        return match.group(1)
    if "비트코인" in prompt or re.search(r"(?<![A-Z0-9])BTC(?![A-Z0-9])", upper):
        return "BTCUSDT"
    if "이더리움" in prompt or re.search(r"(?<![A-Z0-9])ETH(?![A-Z0-9])", upper):
        return "ETHUSDT"
    return None


def _extract_interval_hint(prompt: str) -> CandleInterval | None:
    lower = prompt.lower()
    mapping = {
        "30m": CandleInterval.THIRTY_MINUTES,
        "15m": CandleInterval.FIFTEEN_MINUTES,
        "5m": CandleInterval.FIVE_MINUTES,
        "1h": CandleInterval.ONE_HOUR,
        "4h": CandleInterval.FOUR_HOURS,
        "1d": CandleInterval.ONE_DAY,
        "3d": CandleInterval.THREE_DAYS,
        "1w": CandleInterval.ONE_WEEK,
        "30분봉": CandleInterval.THIRTY_MINUTES,
        "15분봉": CandleInterval.FIFTEEN_MINUTES,
        "5분봉": CandleInterval.FIVE_MINUTES,
        "1시간봉": CandleInterval.ONE_HOUR,
        "4시간봉": CandleInterval.FOUR_HOURS,
        "일봉": CandleInterval.ONE_DAY,
        "주봉": CandleInterval.ONE_WEEK,
    }
    for key, value in mapping.items():
        if key in lower or key in prompt:
            return value
    return None


def _extract_market_types(prompt: str) -> list[str]:
    lower = prompt.lower()
    if "선물" in prompt or "futures" in lower:
        return ["USD_M_FUTURES"]
    if "현물" in prompt or "spot" in lower:
        return ["SPOT"]
    return []


def _extract_excluded_symbols(prompt: str) -> list[str]:
    symbols = []
    upper = prompt.upper()
    for match in re.finditer(
        r"([A-Z]{2,12})(USDT)?(?:는|은|를|을)?\s*(?:제외|빼고)", upper
    ):
        base = match.group(1)
        suffix = match.group(2) or ""
        symbols.append(base + suffix if suffix else base + "USDT")
    if re.search(r"비트코인(?:은|는|을|를)?\s*(?:제외|빼고)", prompt) or re.search(
        r"BTC(?:USDT)?(?:는|은|를|을)?\s*(?:제외|빼고)",
        upper,
    ):
        symbols.append("BTCUSDT")
    return sorted(set(symbols))


def _boost_weights_from_prompt(weights: RerankWeights, prompt: str) -> RerankWeights:
    update = {}
    lower = prompt.lower()
    if (
        "거래량 모양" in prompt
        or "volume shape" in lower
        or "거래량도" in prompt
        or _volume_spike_floor_from_prompt(prompt)
    ):
        update["volume_pattern"] = max(weights.volume_pattern, 0.3)
    if "꼬리" in prompt or "wick" in lower:
        update["wick"] = max(weights.wick, 0.3)
    if "변동성" in prompt or "volatility" in lower:
        update["volatility"] = max(weights.volatility, 0.15)
    if (
        "가격" in prompt
        or "흐름" in prompt
        or "price shape" in lower
        or "비슷하게 오른" in prompt
    ):
        update["price_shape"] = max(weights.price_shape, 0.4)
    return _validated_update(weights, update) if update else weights


def _volume_spike_floor_from_prompt(prompt: str) -> float | None:
    lower = prompt.lower()
    if "volume spike" in lower or "거래량이 터" in prompt or "거래량 터" in prompt:
        return 2.0
    return None


def _normalize_symbol(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    symbol = value.strip().upper()
    if symbol in {"BTC", "ETH"}:
        return symbol + "USDT"
    return symbol


def _parse_interval(value: Any) -> CandleInterval | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return CandleInterval(value.lower())
    except ValueError:
        return None


def _parse_search_profile(value: Any) -> SearchProfile | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return SearchProfile(value.lower())
    except ValueError:
        return None


def _parse_date_range(value: Any) -> DateRange | None:
    if not isinstance(value, dict):
        return None
    start = _parse_datetime(value.get("start_time"))
    end = _parse_datetime(value.get("end_time"))
    if start is None or end is None or end <= start:
        return None
    return DateRange(start_time=start, end_time=end)


def _parse_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _normalize_symbols(value: Any) -> list[str]:
    return [
        symbol
        for symbol in (_normalize_symbol(item) for item in _string_list(value))
        if symbol
    ]


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _optional_float(value: Any) -> float | None:
    if not isinstance(value, (int, float)):
        return None
    return float(value)


def _optional_int(value: Any) -> int | None:
    if not isinstance(value, int):
        return None
    return value
