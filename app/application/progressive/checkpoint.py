from dataclasses import dataclass

from app.chart_interpretation.metadata.models import ExtractedChartMetadata
from app.contracts.search import (
    AnalysisSearchRequest,
    EffectiveSearchOptionRequest,
    InputPattern,
    PatternPoint,
    SearchContext,
    SourceChart,
)
from app.contracts.versions import price_context_schema
from app.core.canonical import canonical_json_hash
from app.market_data.listings import product_form_for_instrument_type
from app.market_data.models import ResolvedMarketSymbol
from app.query_preparation.models import PreparedQuery
from app.search_intent.options import (
    normalize_asset_class,
    query_asset_class,
    query_product_form,
)
from app.shared.enums import (
    ExtractionMethod,
    ProductForm,
    QuerySourceType,
)


@dataclass(frozen=True)
class SearchCheckpoint:
    input_pattern: InputPattern
    search_context: SearchContext
    effective_options: EffectiveSearchOptionRequest
    effective_options_hash: str


class SearchCheckpointBuilder:
    """Build a request-scoped checkpoint while preserving the selected engine id."""

    def build_payload(
        self,
        *,
        prepared: PreparedQuery,
        request: AnalysisSearchRequest,
        metadata: ExtractedChartMetadata,
        market_symbol: ResolvedMarketSymbol | None,
    ) -> tuple[InputPattern, SearchContext]:
        return (
            _input_pattern_from_prepared(
                prepared,
                request,
                metadata,
                market_symbol,
            ),
            _search_context_from_prepared(
                prepared,
                request,
                metadata,
                market_symbol,
            ),
        )

    def build(
        self,
        *,
        prepared: PreparedQuery,
        request: AnalysisSearchRequest,
        metadata: ExtractedChartMetadata,
        market_symbol: ResolvedMarketSymbol | None,
    ) -> SearchCheckpoint:
        input_pattern, search_context = self.build_payload(
            prepared=prepared,
            request=request,
            metadata=metadata,
            market_symbol=market_symbol,
        )
        effective_options = effective_search_options(
            request, prepared.feature.window_size
        )
        effective_options_hash = canonical_json_hash(
            effective_options.model_dump(mode="json", by_alias=True)
        )
        search_context = search_context.model_copy(
            update={
                "context_schema_version": price_context_schema(search_context),
                "effective_search_options_hash": effective_options_hash,
            }
        )
        return SearchCheckpoint(
            input_pattern, search_context, effective_options, effective_options_hash
        )


def _input_pattern_from_prepared(
    prepared: PreparedQuery,
    request: AnalysisSearchRequest,
    metadata: ExtractedChartMetadata,
    market_symbol: ResolvedMarketSymbol | None,
) -> InputPattern:
    source_chart = _source_chart(metadata, market_symbol)
    legacy_identity = None
    if (
        market_symbol is not None
        and market_symbol.asset_class == "crypto"
        and metadata.symbol
    ):
        legacy_identity = _market_identity(
            market_type=_query_market_type(market_symbol),
            exchange=metadata.exchange,
            market_symbol=market_symbol,
        )
    price_levels = prepared.display_price_levels

    points = [
        PatternPoint(x=index, y=round(float(value), 6))
        for index, value in enumerate(price_levels)
    ]
    return InputPattern(
        asset_class=(
            legacy_identity["asset_class"]
            if legacy_identity
            else source_chart.asset_class
        ),
        market=(
            legacy_identity["market"]
            if legacy_identity
            else (source_chart.exchange or "unknown")
        ),
        symbol=source_chart.symbol,
        exchange=(
            legacy_identity["exchange"] if legacy_identity else source_chart.exchange
        ),
        timeframe=source_chart.interval.value if source_chart.interval else None,
        instrument_type=(
            legacy_identity["instrument_type"]
            if legacy_identity
            else source_chart.instrument_type
        ),
        product_form=source_chart.product_form,
        data_provider=(
            legacy_identity["data_provider"]
            if legacy_identity
            else (source_chart.exchange.lower() if source_chart.exchange else None)
        ),
        point_count=len(points),
        extraction_confidence=prepared.extraction_confidence,
        extraction_method=_extraction_method(prepared.source),
        source_chart=source_chart,
        points=points,
    )


def _source_chart(
    metadata: ExtractedChartMetadata,
    market_symbol: ResolvedMarketSymbol | None,
) -> SourceChart:
    asset_class = (
        normalize_asset_class(
            metadata.asset_class
            or (market_symbol.asset_class if market_symbol else None)
        )
        or "unknown"
    )
    exchange = metadata.exchange or (market_symbol.exchange if market_symbol else None)
    instrument_type = metadata.instrument_type or (
        market_symbol.instrument_type if market_symbol else None
    )
    product_form = metadata.product_form
    if product_form is None:
        inferred_product_form = product_form_for_instrument_type(instrument_type)
        product_form = (
            None
            if inferred_product_form == ProductForm.UNKNOWN
            else inferred_product_form
        )
    return SourceChart(
        source_type="image",
        asset_class=asset_class.lower(),
        instrument_name=metadata.instrument_name,
        symbol=metadata.symbol,
        exchange=exchange,
        interval=metadata.interval,
        date_range=metadata.date_range,
        instrument_type=instrument_type,
        product_form=product_form,
        chart_type=metadata.chart_type,
        confidence=metadata.confidence,
        visible_time_ticks=list(metadata.visible_time_ticks),
        date_range_is_inferred=metadata.date_range_is_inferred,
    )


def _query_market_type(market_symbol: ResolvedMarketSymbol | None) -> str | None:
    if market_symbol is None or market_symbol.asset_class != "crypto":
        return None
    return market_symbol.market_type


def _search_context_from_prepared(
    prepared: PreparedQuery,
    request: AnalysisSearchRequest,
    metadata: ExtractedChartMetadata,
    market_symbol: ResolvedMarketSymbol | None,
) -> SearchContext:
    assert request.search_options.search_profile is not None
    return SearchContext(
        search_pipeline_version=request.search_pipeline_version,
        request_id=request.request_id,
        symbol=metadata.symbol,
        timeframe=metadata.interval.value if metadata.interval else None,
        market_type=_query_market_type(market_symbol),
        asset_class=query_asset_class(metadata),
        instrument_type=metadata.instrument_type,
        product_form=query_product_form(metadata),
        range_start=metadata.date_range.start_time if metadata.date_range else None,
        range_end=metadata.date_range.end_time if metadata.date_range else None,
        query_source=prepared.source,
        search_profile=request.search_options.search_profile,
        window_size=prepared.feature.window_size,
        distance_metric=request.search_options.distance_metric,
        feature_version=prepared.feature.feature_version,
        feature_vector=[float(value) for value in prepared.feature.vector],
        imagePriceMask=(prepared.feature.image_price_mask or None)
        if request.search_pipeline_version == "v2"
        else None,
        imagePriceChannels=(prepared.feature.image_price_channels or None)
        if request.search_pipeline_version == "v2"
        else None,
        source_chart=_source_chart(metadata, market_symbol),
    )


def effective_search_options(
    request: AnalysisSearchRequest,
    window_size: int,
) -> EffectiveSearchOptionRequest:
    return EffectiveSearchOptionRequest.model_validate(
        {
            **request.search_options.model_dump(mode="python"),
            "window_size": window_size,
        }
    )


def _market_identity(
    market_type: str | None,
    exchange: str | None,
    market_symbol: ResolvedMarketSymbol,
) -> dict[str, str]:
    normalized_market_type = (market_type or market_symbol.market_type or "").upper()
    resolved_exchange = market_symbol.exchange or exchange
    if not normalized_market_type or not resolved_exchange:
        raise ValueError("resolved source listing requires exchange and market type")
    return {
        "asset_class": market_symbol.asset_class,
        "market": (
            f"{resolved_exchange.upper()}_"
            f"{_market_type_slug(normalized_market_type).upper()}"
        ),
        "exchange": resolved_exchange.upper(),
        "instrument_type": market_symbol.instrument_type,
        "data_provider": (market_symbol.data_provider or resolved_exchange).lower(),
    }


def _market_type_slug(market_type: str) -> str:
    return {
        "USD_M_FUTURES": "usdt_futures",
        "COIN_M_FUTURES": "coin_futures",
        "SPOT": "spot",
    }.get(market_type.upper(), market_type.lower())


def _extraction_method(source: QuerySourceType) -> ExtractionMethod:
    if source == QuerySourceType.DB_OHLCV:
        return ExtractionMethod.DATABASE
    if source == QuerySourceType.DB_OHLCV_WITH_IMAGE_TAIL:
        return ExtractionMethod.DATABASE_WITH_IMAGE_TAIL
    return ExtractionMethod.IMAGE_FALLBACK
