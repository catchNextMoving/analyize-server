from app.chart_interpretation.metadata.models import ExtractedChartMetadata
from app.contracts.search import (
    AnalysisSearchRequest,
    SearchContext,
    SearchFilters,
    SearchResultsRequest,
)
from app.market_data.listings import product_form_for_instrument_type
from app.search_intent.options import (
    candidate_intervals,
    candidate_pool_size,
    known_instrument_type,
    normalize_asset_class,
    query_asset_class,
    query_product_form,
)
from app.shared.enums import (
    AssetScope,
    CandleInterval,
    InstrumentTypeScope,
    MissingFieldCode,
    ProductForm,
    ProductFormScope,
    SymbolMode,
    TimeframeMode,
)
from app.similarity_search.models import SearchOptions


def integrated_scope_missing_fields(
    request: AnalysisSearchRequest,
    metadata: ExtractedChartMetadata,
) -> list[MissingFieldCode]:
    return _scope_missing_fields(
        filters=request.search_options.filters,
        symbol=metadata.symbol,
        timeframe=metadata.interval,
        asset_class=query_asset_class(metadata),
        instrument_type=known_instrument_type(metadata.instrument_type),
        product_form=query_product_form(metadata),
    )


def progressive_scope_missing_fields(
    request: SearchResultsRequest,
    input_interval: CandleInterval | None,
) -> list[MissingFieldCode]:
    return _scope_missing_fields(
        filters=request.search_options.filters,
        symbol=request.search_context.symbol,
        timeframe=input_interval,
        asset_class=context_asset_class(request.search_context),
        instrument_type=known_instrument_type(request.search_context.instrument_type),
        product_form=context_product_form(request.search_context),
    )


def _scope_missing_fields(
    *,
    filters: SearchFilters,
    symbol: str | None,
    timeframe: CandleInterval | None,
    asset_class: str | None,
    instrument_type: str | None,
    product_form: ProductForm | None,
) -> list[MissingFieldCode]:
    missing_fields: list[MissingFieldCode] = []
    if filters.symbol_mode == SymbolMode.SAME_SYMBOL_ONLY and not symbol:
        missing_fields.append(MissingFieldCode.SYMBOL)
    if (
        filters.timeframe_mode
        in {TimeframeMode.EXACT_TIMEFRAME, TimeframeMode.SAME_TIME_UNIT}
        and timeframe is None
    ):
        missing_fields.append(MissingFieldCode.TIMEFRAME)
    if filters.asset_scope == AssetScope.SAME_ASSET_CLASS and not asset_class:
        missing_fields.append(MissingFieldCode.ASSET_CLASS)
    if (
        filters.instrument_type_scope == InstrumentTypeScope.SAME_INSTRUMENT_TYPE
        and not instrument_type
    ):
        missing_fields.append(MissingFieldCode.INSTRUMENT_TYPE)
    if (
        filters.product_form_scope == ProductFormScope.SAME_PRODUCT_FORM
        and product_form is None
    ):
        missing_fields.append(MissingFieldCode.PRODUCT_FORM)
    return missing_fields


def integrated_search_options(
    request: AnalysisSearchRequest,
    metadata: ExtractedChartMetadata,
) -> SearchOptions:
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
        market_types=tuple(market_type.upper() for market_type in filters.market_types),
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


def context_asset_class(search_context: SearchContext) -> str | None:
    if search_context.asset_class and search_context.asset_class != "unknown":
        return normalize_asset_class(search_context.asset_class)
    if (
        search_context.source_chart
        and search_context.source_chart.asset_class != "unknown"
    ):
        return normalize_asset_class(search_context.source_chart.asset_class)
    if search_context.market_type: return "crypto"  # fmt: skip # noqa: E701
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


def _include_symbols(
    symbol_mode: SymbolMode,
    query_symbol: str | None,
) -> tuple[str, ...]:
    if symbol_mode != SymbolMode.SAME_SYMBOL_ONLY: return ()  # fmt: skip # noqa: E701
    assert query_symbol is not None
    return (query_symbol.upper(),)


def _scope_values(enabled: bool, value: str | None) -> tuple[str, ...]:
    if not enabled: return ()  # fmt: skip # noqa: E701
    assert value is not None
    return (value,)


def _product_form_scope_values(
    enabled: bool,
    value: ProductForm | None,
) -> tuple[ProductForm, ...]:
    if not enabled: return ()  # fmt: skip # noqa: E701
    assert value is not None
    return (value,)
