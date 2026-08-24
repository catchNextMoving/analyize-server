from app.domain.enums import (
    AssetScope,
    CandleInterval,
    InstrumentTypeScope,
    MINUTE_CANDLE_INTERVALS,
    ProductForm,
    ProductFormScope,
    SymbolMode,
    TimeframeMode,
)
from app.domain.listings import product_form_for_instrument_type
from app.domain.models import CANDIDATE_POOL_MULTIPLIER, SearchOptions
from app.features.chart_metadata import ExtractedChartMetadata
from app.schemas.analysis import AnalysisSearchRequest, SearchContext, SearchResultsRequest


def integrated_scope_missing_fields(
    request: AnalysisSearchRequest,
    metadata: ExtractedChartMetadata,
) -> list[str]:
    missing_fields: list[str] = []
    filters = request.search_options.filters
    if filters.symbol_mode == SymbolMode.SAME_SYMBOL_ONLY and not metadata.symbol:
        missing_fields.append("symbol")
    if (
        filters.timeframe_mode
        in {TimeframeMode.EXACT_TIMEFRAME, TimeframeMode.SAME_TIME_UNIT}
        and metadata.interval is None
    ):
        missing_fields.append("interval")
    if filters.asset_scope == AssetScope.SAME_ASSET_CLASS and not query_asset_class(
        metadata
    ):
        missing_fields.append("asset_class")
    if (
        filters.instrument_type_scope == InstrumentTypeScope.SAME_INSTRUMENT_TYPE
        and not known_instrument_type(metadata.instrument_type)
    ):
        missing_fields.append("instrument_type")
    if (
        filters.product_form_scope == ProductFormScope.SAME_PRODUCT_FORM
        and query_product_form(metadata) is None
    ):
        missing_fields.append("product_form")
    return missing_fields


def progressive_scope_missing_fields(
    request: SearchResultsRequest,
    input_interval: CandleInterval | None,
) -> list[str]:
    missing_fields: list[str] = []
    filters = request.search_options.filters
    if (
        filters.symbol_mode == SymbolMode.SAME_SYMBOL_ONLY
        and not request.search_context.symbol
    ):
        missing_fields.append("symbol")
    if (
        filters.timeframe_mode
        in {TimeframeMode.EXACT_TIMEFRAME, TimeframeMode.SAME_TIME_UNIT}
        and input_interval is None
    ):
        missing_fields.append("timeframe")
    if (
        filters.asset_scope == AssetScope.SAME_ASSET_CLASS
        and not context_asset_class(request.search_context)
    ):
        missing_fields.append("asset_class")
    if (
        filters.instrument_type_scope == InstrumentTypeScope.SAME_INSTRUMENT_TYPE
        and not known_instrument_type(request.search_context.instrument_type)
    ):
        missing_fields.append("instrument_type")
    if (
        filters.product_form_scope == ProductFormScope.SAME_PRODUCT_FORM
        and not context_product_form(request.search_context)
    ):
        missing_fields.append("product_form")
    return missing_fields


def integrated_search_options(
    request: AnalysisSearchRequest,
    metadata: ExtractedChartMetadata,
) -> SearchOptions:
    filters = request.search_options.filters
    return _build_search_options(
        request=request,
        query_interval=metadata.interval,
        query_symbol=metadata.symbol,
        asset_class=query_asset_class(metadata),
        instrument_type=known_instrument_type(metadata.instrument_type),
        product_form=query_product_form(metadata),
    )


def progressive_search_options(
    request: SearchResultsRequest,
    input_interval: CandleInterval | None,
) -> SearchOptions:
    return _build_search_options(
        request=request,
        query_interval=input_interval,
        query_symbol=request.search_context.symbol,
        asset_class=context_asset_class(request.search_context),
        instrument_type=known_instrument_type(request.search_context.instrument_type),
        product_form=context_product_form(request.search_context),
    )


def _build_search_options(
    *,
    request: AnalysisSearchRequest | SearchResultsRequest,
    query_interval: CandleInterval | None,
    query_symbol: str | None,
    asset_class: str | None,
    instrument_type: str | None,
    product_form: ProductForm | None,
) -> SearchOptions:
    filters = request.search_options.filters
    return SearchOptions(
        search_profile=request.search_options.search_profile,
        top_k=request.search_options.top_k,
        candidate_pool_size=candidate_pool_size(request.search_options.top_k),
        distance_metric=request.search_options.distance_metric,
        candidate_intervals=candidate_intervals(
            filters.timeframe_mode,
            query_interval,
        ),
        market_types=tuple(
            market_type.upper() for market_type in filters.market_types
        ),
        asset_classes=_scope_values(
            filters.asset_scope == AssetScope.SAME_ASSET_CLASS,
            asset_class,
        ),
        instrument_types=_scope_values(
            filters.instrument_type_scope == InstrumentTypeScope.SAME_INSTRUMENT_TYPE,
            instrument_type,
        ),
        product_forms=_product_form_scope_values(
            filters.product_form_scope == ProductFormScope.SAME_PRODUCT_FORM,
            product_form,
        ),
        include_symbols=_include_symbols(filters.symbol_mode, query_symbol),
        start_time_from=filters.start_time_from,
        end_time_to=filters.end_time_to,
        exclude_symbols=tuple(symbol.upper() for symbol in filters.exclude_symbols),
        min_avg_quote_volume=filters.min_avg_quote_volume,
        min_max_quote_volume=filters.min_max_quote_volume,
        min_total_quote_volume=filters.min_total_quote_volume,
        min_volume_spike_ratio=filters.min_volume_spike_ratio,
    )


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


def context_asset_class(search_context: SearchContext) -> str | None:
    if search_context.asset_class and search_context.asset_class != "unknown":
        return normalize_asset_class(search_context.asset_class)
    if (
        search_context.source_chart
        and search_context.source_chart.asset_class != "unknown"
    ):
        return normalize_asset_class(search_context.source_chart.asset_class)
    if search_context.market_type:
        return "crypto"
    if search_context.symbol and search_context.symbol.upper().endswith(
        ("USDT", "BTC", "ETH")
    ):
        return "crypto"
    return None


def context_product_form(search_context: SearchContext) -> ProductForm | None:
    if (
        search_context.product_form
        and search_context.product_form != ProductForm.UNKNOWN
    ):
        return search_context.product_form
    if search_context.source_chart and search_context.source_chart.product_form:
        if search_context.source_chart.product_form != ProductForm.UNKNOWN:
            return search_context.source_chart.product_form
    inferred = product_form_for_instrument_type(search_context.instrument_type)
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


def _include_symbols(
    symbol_mode: SymbolMode,
    query_symbol: str | None,
) -> tuple[str, ...]:
    if symbol_mode != SymbolMode.SAME_SYMBOL_ONLY:
        return ()
    assert query_symbol is not None
    return (query_symbol.upper(),)


def _scope_values(enabled: bool, value: str | None) -> tuple[str, ...]:
    if not enabled:
        return ()
    assert value is not None
    return (value,)


def _product_form_scope_values(
    enabled: bool,
    value: ProductForm | None,
) -> tuple[ProductForm, ...]:
    if not enabled:
        return ()
    assert value is not None
    return (value,)
