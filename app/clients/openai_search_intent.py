import json
import logging
from datetime import datetime
from time import perf_counter
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import ValidationError

from app.clients.openai_client import OpenAIClient
from app.domain.enums import WarningCode
from app.external_io import ProviderError, ProviderInvalidResponse
from app.features.chart_metadata import ExtractedChartMetadata
from app.features.search_intent import (
    HeuristicSearchIntentResolver,
    SearchIntentResolution,
    SearchIntentResolver,
    resolution_from_payload,
)
from app.schemas.analysis import AnalysisSearchRequest, WarningMessage

logger = logging.getLogger(__name__)


SEARCH_INTENT_PROMPT = """\
You convert a user's crypto chart-search request into structured search options.

The search engine can execute only the schema below. Do not invent unsupported fields.

Separate intent into:
- metadata_overrides: symbol, interval, date_range when explicitly stated
- search_options: search_profile, top_k
- filters: hard filters that remove candidates
- rerank_weights: preferences for final ordering
- unsupported_conditions: conditions that cannot be represented by the schema

Use hard filters for explicit constraints such as market type, excluded symbols,
date ranges, quote-volume floors, and volume-spike floors.
Use rerank_weights for similarity preferences such as price shape, candle shape,
wick position, volume pattern, and volatility.

Qualitative defaults:
- "volume spike", "거래량이 터진", "거래량 터짐" -> set min_volume_spike_ratio to 2.0 unless a numeric ratio is stated
- "similar volume shape", "거래량 모양도 비슷" -> set volume_pattern to at least 0.3
- "similar rise", "비슷하게 오른", "가격 흐름" -> set price_shape to at least 0.4
- "last/end volume spike" cannot be hard-filtered by exact position in the MVP schema.
  Still apply the approximate volume-spike filter and volume_pattern reranking, and
  put only the unsupported positional part in unsupported_conditions.

Supported MVP values:
- search_profile: fixed_window
- interval: 5m, 15m, 30m, 1h, 4h, 1d, 3d, 1w
- top_k: 10, 20, or 30
- market_types: USD_M_FUTURES, SPOT, COIN_M_FUTURES
- distance_metric is not interpreted here; the server currently supports l2.

quote_volume is denominated in the market quote asset. If a KRW amount appears
and no FX conversion context is provided, put that condition in unsupported_conditions.

Return only JSON matching the schema.
"""


class OpenAISearchIntentResolver(SearchIntentResolver):
    def __init__(
        self,
        api_key: str,
        model: str,
        timeout_seconds: int = 20,
        confidence_threshold: float = 0.65,
        default_timezone: str = "Asia/Seoul",
        fallback_resolver: SearchIntentResolver | None = None,
        client: OpenAIClient | None = None,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.confidence_threshold = confidence_threshold
        self.default_timezone = _zoneinfo(default_timezone)
        self.fallback_resolver = fallback_resolver or HeuristicSearchIntentResolver()
        self.client = client or OpenAIClient(api_key, timeout_seconds)

    def resolve(
        self,
        request: AnalysisSearchRequest,
        metadata: ExtractedChartMetadata,
    ) -> SearchIntentResolution:
        fallback = self.fallback_resolver.resolve(request, metadata)
        if not request.prompt_text:
            return fallback
        started_at = perf_counter()
        try:
            payload = self._request_intent(fallback.request, fallback.metadata)
            try:
                resolved = resolution_from_payload(
                    request=fallback.request,
                    metadata=fallback.metadata,
                    payload=payload,
                    confidence_threshold=self.confidence_threshold,
                )
            except (ValidationError, ValueError, TypeError) as exc:
                raise ProviderInvalidResponse(
                    "OpenAI search intent response was invalid"
                ) from exc
        except ProviderError as exc:
            logger.warning(
                "OpenAI search intent interpretation failed",
                extra={
                    "request_id": request.request_id,
                    "failure_stage": "openai_search_intent",
                    "error_type": type(exc).__name__,
                    "elapsed_ms": round((perf_counter() - started_at) * 1000),
                },
            )
            return SearchIntentResolution(
                request=fallback.request,
                metadata=fallback.metadata,
                warnings=[
                    *fallback.warnings,
                    WarningMessage(
                        code=WarningCode.SEARCH_INTENT_INTERPRETATION_FAILED,
                        message="OpenAI search intent interpretation failed",
                    ),
                ],
            )

        return SearchIntentResolution(
            request=resolved.request,
            metadata=resolved.metadata,
            warnings=[*fallback.warnings, *resolved.warnings],
        )

    def _request_intent(
        self,
        request: AnalysisSearchRequest,
        metadata: ExtractedChartMetadata,
    ) -> dict[str, Any]:
        response = self.client.create_response(
            timeout_seconds=self.timeout_seconds,
            model=self.model,
            input=[
                {
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": SEARCH_INTENT_PROMPT},
                        {
                            "type": "input_text",
                            "text": json.dumps(
                                {
                                    "current_date": datetime.now(self.default_timezone)
                                    .date()
                                    .isoformat(),
                                    "default_timezone": self.default_timezone.key,
                                    "prompt_text": request.prompt_text,
                                    "known_metadata": {
                                        "symbol": metadata.symbol,
                                        "interval": (
                                            metadata.interval.value
                                            if metadata.interval
                                            else None
                                        ),
                                        "date_range": (
                                            {
                                                "start_time": (
                                                    metadata.date_range.start_time.isoformat()
                                                ),
                                                "end_time": (
                                                    metadata.date_range.end_time.isoformat()
                                                ),
                                            }
                                            if metadata.date_range
                                            else None
                                        ),
                                    },
                                    "current_search_options": request.search_options.model_dump(
                                        mode="json"
                                    ),
                                },
                                ensure_ascii=False,
                            ),
                        },
                    ],
                }
            ],
            text={
                "format": {
                    "type": "json_schema",
                    "name": "search_intent",
                    "strict": True,
                    "schema": _search_intent_schema(),
                }
            },
        )
        output_text = getattr(response, "output_text", None)
        if not output_text:
            raise ProviderInvalidResponse("OpenAI response did not include output_text")
        try:
            payload = json.loads(output_text)
        except json.JSONDecodeError as exc:
            raise ProviderInvalidResponse("OpenAI response was not valid JSON") from exc
        if not isinstance(payload, dict):
            raise ProviderInvalidResponse("OpenAI response must be a JSON object")
        return payload


def _search_intent_schema() -> dict[str, Any]:
    nullable_number = {"type": ["number", "null"], "minimum": 0}
    nullable_string = {"type": ["string", "null"]}
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "metadata_overrides": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "symbol": nullable_string,
                    "interval": {
                        "type": ["string", "null"],
                        "enum": [
                            "5m",
                            "15m",
                            "30m",
                            "1h",
                            "4h",
                            "1d",
                            "3d",
                            "1w",
                            None,
                        ],
                    },
                    "date_range": {
                        "type": ["object", "null"],
                        "additionalProperties": False,
                        "properties": {
                            "start_time": nullable_string,
                            "end_time": nullable_string,
                        },
                        "required": ["start_time", "end_time"],
                    },
                },
                "required": ["symbol", "interval", "date_range"],
            },
            "search_options": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "search_profile": {
                        "type": ["string", "null"],
                        "enum": ["fixed_window", None],
                    },
                    "top_k": {"type": ["integer", "null"], "enum": [10, 20, 30, None]},
                },
                "required": ["search_profile", "top_k"],
            },
            "filters": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "market_types": {"type": "array", "items": {"type": "string"}},
                    "exclude_symbols": {"type": "array", "items": {"type": "string"}},
                    "start_time_from": nullable_string,
                    "end_time_to": nullable_string,
                    "min_avg_quote_volume": nullable_number,
                    "min_max_quote_volume": nullable_number,
                    "min_total_quote_volume": nullable_number,
                    "min_volume_spike_ratio": nullable_number,
                },
                "required": [
                    "market_types",
                    "exclude_symbols",
                    "start_time_from",
                    "end_time_to",
                    "min_avg_quote_volume",
                    "min_max_quote_volume",
                    "min_total_quote_volume",
                    "min_volume_spike_ratio",
                ],
            },
            "rerank_weights": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "price_shape": nullable_number,
                    "candle_shape": nullable_number,
                    "wick": nullable_number,
                    "volume_pattern": nullable_number,
                    "volatility": nullable_number,
                },
                "required": [
                    "price_shape",
                    "candle_shape",
                    "wick",
                    "volume_pattern",
                    "volatility",
                ],
            },
            "unsupported_conditions": {"type": "array", "items": {"type": "string"}},
            "confidence": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
        },
        "required": [
            "metadata_overrides",
            "search_options",
            "filters",
            "rerank_weights",
            "unsupported_conditions",
            "confidence",
        ],
    }


def _zoneinfo(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        return ZoneInfo("Asia/Seoul")
