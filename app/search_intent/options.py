from app.chart_interpretation.metadata.models import ExtractedChartMetadata
from app.market_data.listings import product_form_for_instrument_type
from app.shared.enums import (
    MINUTE_CANDLE_INTERVALS,
    CandleInterval,
    ProductForm,
    TimeframeMode,
)
from app.shared.limits import CANDIDATE_POOL_MULTIPLIER


def candidate_pool_size(result_limit: int) -> int:
    return result_limit * CANDIDATE_POOL_MULTIPLIER


def candidate_intervals(
    timeframe_mode: TimeframeMode,
    query_interval: CandleInterval | None,
) -> tuple[CandleInterval, ...]:
    if timeframe_mode == TimeframeMode.ANY_TIMEFRAME:
        return tuple(CandleInterval)
    assert query_interval is not None
    if timeframe_mode == TimeframeMode.EXACT_TIMEFRAME:
        return (query_interval,)
    return tuple(
        interval
        for interval in CandleInterval
        if _time_unit(interval) == _time_unit(query_interval)
    )


def query_asset_class(metadata: ExtractedChartMetadata) -> str | None:
    explicit = normalize_asset_class(metadata.asset_class)
    if explicit:
        return explicit
    if metadata.symbol and metadata.symbol.upper().endswith(("USDT", "BTC", "ETH")):
        return "crypto"
    return None


def query_product_form(metadata: ExtractedChartMetadata) -> ProductForm | None:
    if metadata.product_form and metadata.product_form != ProductForm.UNKNOWN:
        return metadata.product_form
    inferred = product_form_for_instrument_type(metadata.instrument_type)
    return None if inferred == ProductForm.UNKNOWN else inferred


def known_instrument_type(value: str | None) -> str | None:
    if not value:
        return None
    normalized = value.strip().lower()
    if normalized in {"", "unknown"}:
        return None
    return normalized


def normalize_asset_class(value: str | None) -> str | None:
    if not value:
        return None
    normalized = value.strip().lower()
    if normalized in {"", "unknown"}:
        return None
    return {
        "stock": "equity",
        "stocks": "equity",
        "crypto_asset": "crypto",
        "cryptocurrency": "crypto",
    }.get(normalized, normalized)


def _time_unit(interval: CandleInterval) -> str:
    if interval in MINUTE_CANDLE_INTERVALS:
        return "minute"
    if interval == CandleInterval.ONE_HOUR or interval == CandleInterval.FOUR_HOURS:
        return "hour"
    if interval == CandleInterval.ONE_DAY:
        return "day"
    return "week"
