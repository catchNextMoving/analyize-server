import base64
import json
import logging
from datetime import datetime
from time import perf_counter
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.adapters.openai_client import OpenAIClient
from app.chart_interpretation.metadata.chart_metadata import ChartMetadataExtractor
from app.chart_interpretation.metadata.models import ExtractedChartMetadata
from app.contracts.search import AnalysisSearchRequest, DateRange, WarningMessage
from app.market_data.listings import normalize_product_form
from app.shared.enums import AccountTier, CandleInterval, WarningCode
from app.shared.external_io import ProviderError, ProviderInvalidResponse

logger = logging.getLogger(__name__)


CHART_METADATA_PROMPT = """\
Inspect the supplied image for a financial candlestick chart. Return null for
instrument_name, symbol and interval when the image does not show a price chart.
Extract source-chart metadata for a chart-shape similarity search pipeline.

Fields:
- instrument_name: displayed instrument or company name, e.g. 온코닉테라퓨틱스
- symbol: displayed ticker, market code, or trading pair when present; null when only a name is shown
- asset_class: one of crypto, stock, etf, index, commodity, forex, or unknown
- instrument_type: e.g. spot, perpetual, futures, common_stock, or null
- product_form: cash, derivative, or null
- exchange: exchange or app source, e.g. Binance, KRX, Kiwoom; null when unknown
- interval: one of 5m, 15m, 30m, 1h, 4h, 1d, 3d, 1w
- visible_start_time: ISO 8601 timestamp for the left edge of the visible chart range
- visible_end_time: ISO 8601 timestamp for the right edge of the visible chart range
- visible_time_ticks: date/time tick labels visible on the x-axis
- date_range_is_inferred: true when start/end are estimated from visible ticks, interval, and candle spacing
- date_range_inference_reason: concise reason for date range inference, or null
- chart_type: e.g. candlestick
- confidence: 0.0 to 1.0
- uncertain_fields

Do not convert a stock name into a cryptocurrency pair. Do not guess symbol or interval when unknown.
Read the plotted instrument and active candle interval from their visible labels.
Ignore watchlists, order books, comparison tickers, unselected tabs and the chart's visible range.
Return null for the interval if the selected label is missing, ambiguous or unsupported.
Recognize localized timeframe labels. In Korean chart UIs, 5분/15분/30분 mean
5m/15m/30m, 일 means 1d, and 주 means 1w.
For visible_start_time and visible_end_time, infer an approximate range when:
- at least one full x-axis date/time tick is visible, and
- the interval is visible, and
- the candle spacing/count makes the range reasonably inferable.

If date/time labels are partially cropped, use the visible ticks plus candle count and interval to estimate the left/right visible range. Set date_range_is_inferred=true and include visible_start_time or visible_end_time in uncertain_fields when approximate.
Never infer visible_start_time or visible_end_time later than the current date supplied below. If the right edge looks like the latest live market candle, visible_end_time should be at or before the supplied current date.
If the chart does not explicitly show a timezone, use the default chart timezone supplied below. Include timezone offsets in visible_start_time and visible_end_time.
If there is not enough evidence to infer the range, return null.
Return only JSON matching the schema.
"""


class OpenAIChartMetadataExtractor(ChartMetadataExtractor):
    def __init__(
        self,
        api_key: str,
        model: str,
        timeout_seconds: int = 20,
        confidence_threshold: float = 0.65,
        default_timezone: str = "Asia/Seoul",
        fallback_extractor: ChartMetadataExtractor | None = None,
        client: OpenAIClient | None = None,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.confidence_threshold = confidence_threshold
        self.default_timezone = _zoneinfo(default_timezone)
        self.fallback_extractor = fallback_extractor or ChartMetadataExtractor()
        self.client = client or OpenAIClient(api_key, timeout_seconds)

    def extract(
        self,
        request: AnalysisSearchRequest,
        image_bytes: bytes | None = None,
        image_filename: str | None = None,
    ) -> ExtractedChartMetadata:
        fallback = self.fallback_extractor.extract(
            request=request,
            image_bytes=image_bytes,
            image_filename=image_filename,
        )
        if (
            request.account_tier == AccountTier.FREE
            or not image_bytes
            or (not fallback.missing_fields and fallback.image_metadata_visible)
        ):
            return fallback

        started_at = perf_counter()
        try:
            payload = self._request_metadata(image_bytes, image_filename)
        except ProviderError as exc:
            logger.warning(
                "OpenAI chart metadata extraction failed",
                extra={
                    "request_id": request.request_id,
                    "failure_stage": "openai_metadata",
                    "error_type": type(exc).__name__,
                    "elapsed_ms": round((perf_counter() - started_at) * 1000),
                },
            )
            return ExtractedChartMetadata(
                symbol=fallback.symbol,
                interval=fallback.interval,
                date_range=fallback.date_range,
                warnings=[
                    *fallback.warnings,
                    WarningMessage(
                        code=WarningCode.METADATA_EXTRACTION_FAILED,
                        message="OpenAI chart metadata extraction failed",
                    ),
                ],
                instrument_name=fallback.instrument_name,
                asset_class=fallback.asset_class,
                instrument_type=fallback.instrument_type,
                product_form=fallback.product_form,
                exchange=fallback.exchange,
                chart_type=fallback.chart_type,
                confidence=fallback.confidence,
                image_instrument_visible=fallback.image_instrument_visible,
                image_interval_visible=fallback.image_interval_visible,
                uncertain_fields=fallback.uncertain_fields,
                visible_time_ticks=fallback.visible_time_ticks,
                date_range_is_inferred=fallback.date_range_is_inferred,
                date_range_inference_reason=fallback.date_range_inference_reason,
            )

        parsed = _metadata_from_payload(payload, default_timezone=self.default_timezone)
        warnings = [*fallback.warnings, *parsed.warnings]
        low_confidence = (
            parsed.confidence is not None
            and parsed.confidence < self.confidence_threshold
        )
        if low_confidence:
            warnings.append(
                WarningMessage(
                    code=WarningCode.LOW_METADATA_CONFIDENCE,
                    message=f"metadata confidence is low: {parsed.confidence:.2f}",
                )
            )
        if _has_partial_date_range(payload):
            warnings.append(
                WarningMessage(
                    code=WarningCode.PARTIAL_DATE_RANGE,
                    message="visible_start_time and visible_end_time must both be present",
                )
            )
        uncertain_fields = _normalize_uncertain_fields(parsed.uncertain_fields)
        warnings.extend(_uncertain_field_warnings(uncertain_fields))
        parsed_symbol = (
            None if low_confidence or "symbol" in uncertain_fields else parsed.symbol
        )
        parsed_interval = (
            None
            if low_confidence or "interval" in uncertain_fields
            else parsed.interval
        )
        parsed_date_range = (
            None
            if low_confidence or _date_range_is_uncertain(uncertain_fields)
            else parsed.date_range
        )

        source = request.source_chart
        return ExtractedChartMetadata(
            symbol=request.symbol
            or (source.symbol if source else None)
            or (fallback.symbol if fallback.image_instrument_visible else None)
            or parsed_symbol
            or fallback.symbol,
            image_instrument_visible=fallback.image_instrument_visible
            or (
                not low_confidence
                and parsed.confidence is not None
                and bool(
                    parsed_symbol
                    or (
                        parsed.instrument_name
                        and "instrument_name" not in uncertain_fields
                    )
                )
            ),
            image_interval_visible=fallback.image_interval_visible
            or (parsed.confidence is not None and parsed_interval is not None),
            interval=request.interval
            or (source.interval if source else None)
            or (fallback.interval if fallback.image_interval_visible else None)
            or parsed_interval
            or fallback.interval,
            date_range=request.date_range or fallback.date_range or parsed_date_range,
            warnings=warnings,
            instrument_name=parsed.instrument_name or fallback.instrument_name,
            asset_class=parsed.asset_class or fallback.asset_class,
            instrument_type=parsed.instrument_type or fallback.instrument_type,
            product_form=parsed.product_form or fallback.product_form,
            exchange=parsed.exchange or fallback.exchange,
            chart_type=parsed.chart_type or fallback.chart_type,
            confidence=parsed.confidence,
            uncertain_fields=parsed.uncertain_fields,
            visible_time_ticks=parsed.visible_time_ticks,
            date_range_is_inferred=parsed.date_range_is_inferred,
            date_range_inference_reason=parsed.date_range_inference_reason,
        )

    def _request_metadata(
        self, image_bytes: bytes, image_filename: str | None
    ) -> dict[str, Any]:
        response = self.client.create_response(
            timeout_seconds=self.timeout_seconds,
            model=self.model,
            input=[
                {
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": CHART_METADATA_PROMPT},
                        {
                            "type": "input_text",
                            "text": (
                                "Current date in default chart timezone: "
                                f"{datetime.now(self.default_timezone).date().isoformat()}\n"
                                f"Default chart timezone: {self.default_timezone.key}"
                            ),
                        },
                        {
                            "type": "input_image",
                            "image_url": _data_url(image_bytes, image_filename),
                        },
                    ],
                }
            ],
            text={
                "format": {
                    "type": "json_schema",
                    "name": "chart_metadata",
                    "strict": True,
                    "schema": _metadata_schema(),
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


def _metadata_from_payload(
    payload: dict[str, Any],
    default_timezone: ZoneInfo | None = None,
) -> ExtractedChartMetadata:
    resolved_timezone = default_timezone or ZoneInfo("Asia/Seoul")
    interval = _parse_interval(payload.get("interval"))
    date_range = _parse_date_range(
        payload.get("visible_start_time"),
        payload.get("visible_end_time"),
        default_timezone=resolved_timezone,
    )
    uncertain_fields = payload.get("uncertain_fields") or []
    if not isinstance(uncertain_fields, list):
        uncertain_fields = []
    visible_time_ticks = payload.get("visible_time_ticks") or []
    if not isinstance(visible_time_ticks, list):
        visible_time_ticks = []

    return ExtractedChartMetadata(
        symbol=_normalize_symbol(payload.get("symbol")),
        interval=interval,
        date_range=date_range,
        warnings=[],
        instrument_name=_normalize_optional_string(payload.get("instrument_name")),
        asset_class=_normalize_optional_string(payload.get("asset_class")),
        instrument_type=_normalize_optional_string(payload.get("instrument_type")),
        product_form=normalize_product_form(
            _normalize_optional_string(payload.get("product_form"))
        ),
        exchange=_normalize_optional_string(payload.get("exchange")),
        chart_type=_normalize_optional_string(payload.get("chart_type")),
        confidence=_normalize_confidence(payload.get("confidence")),
        uncertain_fields=tuple(str(field) for field in uncertain_fields),
        visible_time_ticks=tuple(str(tick) for tick in visible_time_ticks),
        date_range_is_inferred=bool(payload.get("date_range_is_inferred")),
        date_range_inference_reason=_normalize_optional_string(
            payload.get("date_range_inference_reason")
        ),
    )


def _has_partial_date_range(payload: dict[str, Any]) -> bool:
    has_start = bool(payload.get("visible_start_time"))
    has_end = bool(payload.get("visible_end_time"))
    return has_start != has_end


def _normalize_uncertain_fields(fields: tuple[str, ...]) -> set[str]:
    return {field.strip().lower() for field in fields if field.strip()}


def _date_range_is_uncertain(fields: set[str]) -> bool:
    return any(
        field in fields
        for field in ("date_range", "visible_start_time", "visible_end_time")
    )


def _uncertain_field_warnings(fields: set[str]) -> list[WarningMessage]:
    if not fields:
        return []
    return [
        WarningMessage(
            code=WarningCode.MISSING_CHART_METADATA,
            message="metadata extractor marked fields as uncertain: "
            + ", ".join(sorted(fields)),
        )
    ]


def _metadata_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "instrument_name": {"type": ["string", "null"]},
            "symbol": {"type": ["string", "null"]},
            "asset_class": {
                "type": ["string", "null"],
                "enum": [
                    "crypto",
                    "stock",
                    "etf",
                    "index",
                    "commodity",
                    "forex",
                    "unknown",
                    None,
                ],
            },
            "instrument_type": {"type": ["string", "null"]},
            "product_form": {
                "type": ["string", "null"],
                "enum": ["cash", "derivative", None],
            },
            "exchange": {"type": ["string", "null"]},
            "interval": {
                "type": ["string", "null"],
                "enum": ["5m", "15m", "30m", "1h", "4h", "1d", "3d", "1w", None],
            },
            "visible_start_time": {"type": ["string", "null"]},
            "visible_end_time": {"type": ["string", "null"]},
            "visible_time_ticks": {
                "type": "array",
                "items": {"type": "string"},
            },
            "date_range_is_inferred": {"type": "boolean"},
            "date_range_inference_reason": {"type": ["string", "null"]},
            "chart_type": {"type": ["string", "null"]},
            "confidence": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
            "uncertain_fields": {
                "type": "array",
                "items": {"type": "string"},
            },
        },
        "required": [
            "instrument_name",
            "symbol",
            "asset_class",
            "instrument_type",
            "product_form",
            "exchange",
            "interval",
            "visible_start_time",
            "visible_end_time",
            "visible_time_ticks",
            "date_range_is_inferred",
            "date_range_inference_reason",
            "chart_type",
            "confidence",
            "uncertain_fields",
        ],
    }


def _parse_interval(value: Any) -> CandleInterval | None:
    if not isinstance(value, str):
        return None
    try:
        return CandleInterval(value.lower())
    except ValueError:
        return None


def _parse_date_range(
    start_value: Any,
    end_value: Any,
    default_timezone: ZoneInfo,
) -> DateRange | None:
    start = _parse_datetime(start_value, default_timezone)
    end = _parse_datetime(end_value, default_timezone)
    if start is None or end is None or end <= start:
        return None
    return DateRange(start_time=start, end_time=end)


def _parse_datetime(value: Any, default_timezone: ZoneInfo) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=default_timezone)
    return parsed.astimezone(default_timezone)


def _zoneinfo(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        return ZoneInfo("Asia/Seoul")


def _normalize_symbol(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip().upper()


def _normalize_optional_string(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip()


def _normalize_confidence(value: Any) -> float | None:
    if not isinstance(value, (int, float)):
        return None
    return max(0.0, min(1.0, float(value)))


def _data_url(image_bytes: bytes, image_filename: str | None) -> str:
    mime_type = _mime_type(image_bytes, image_filename)
    encoded = base64.b64encode(image_bytes).decode("ascii")
    return f"data:{mime_type};base64,{encoded}"


def _mime_type(image_bytes: bytes, image_filename: str | None) -> str:
    filename = (image_filename or "").lower()
    if (
        filename.endswith(".jpg")
        or filename.endswith(".jpeg")
        or image_bytes.startswith(b"\xff\xd8")
    ):
        return "image/jpeg"
    if filename.endswith(".webp"):
        return "image/webp"
    return "image/png"
