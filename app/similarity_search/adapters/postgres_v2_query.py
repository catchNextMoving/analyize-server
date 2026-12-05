from typing import Any

from app.candle_features.models import (
    FEATURE_VERSION,
)
from app.market_data.shape_identity import shape_symbol_aliases
from app.shared.enums import CandleInterval
from app.similarity_search.adapters.postgres_filters import (
    _classification_filters,
    _feature_table_name,
    _placeholders,
    _price_feature_table_name,
    _vector_literal,
)
from app.similarity_search.models import SearchOptions
from app.similarity_search.policy import (
    SUPPORTED_SHORT_INTERVAL_EXCHANGES,
    SUPPORTED_SHORT_INTERVAL_MARKET_TYPES,
    SUPPORTED_SHORT_INTERVAL_SYMBOLS,
    SUPPORTED_SHORT_INTERVALS,
)


def _v2_feature_join(window_size: int, channel: str, *, exact: bool) -> str:
    sidecar_table = _price_feature_table_name(window_size)
    fixed_table = _feature_table_name(window_size)
    match = """
        feature.market_symbol_id = price_feature.market_symbol_id
        and feature.interval_code = price_feature.interval_code
        and feature.window_start_time = price_feature.window_start_time
        and feature.feature_version = price_feature.feature_version
    """
    if exact:
        return f"""
            from {sidecar_table} price_feature
            join {fixed_table} feature on {match}
        """
    if channel == "price":
        source_table, source_alias = sidecar_table, "price_feature"
        lookup_table, lookup_alias = fixed_table, "feature"
    else:
        source_table, source_alias = fixed_table, "feature"
        lookup_table, lookup_alias = sidecar_table, "price_feature"
    # OFFSET 0 prevents flattening into a full-table hash join before ANN ordering.
    # Keep the matching row and all filters before LIMIT; never truncate seeds early.
    return f"""
        from {source_table} {source_alias}
        join lateral (
            select {lookup_alias}.*
            from {lookup_table} {lookup_alias}
            where {match}
            offset 0
        ) {lookup_alias} on true
    """


def _v2_sidecar_query(
    window_size: int,
    price_vector: tuple[float, ...],
    interval: CandleInterval,
    options: SearchOptions,
    limit: int,
    *,
    channel: str = "price",
    exact: bool = False,
) -> tuple[str, tuple[Any, ...]]:
    if channel not in {"price", "structure"}: raise ValueError("unsupported V2 retrieval channel")  # fmt: skip # noqa: E701
    sidecar_conditions, sidecar_params = _v2_candidate_conditions(interval, options)
    if channel == "structure" and not exact:
        # LATERAL prevents the planner from propagating the sidecar partition key.
        intervals = options.candidate_intervals or (interval,)
        sidecar_conditions.append(
            f"feature.interval_code in ({_placeholders(len(intervals))})"
        )
        sidecar_params.extend(value.value for value in intervals)
        # The lateral join equates version and start time. Apply these bounds to
        # the driving HNSW rows before touching the matching price-side record.
        sidecar_conditions.append("feature.feature_version = %s")
        sidecar_params.append(FEATURE_VERSION)
        if options.start_time_from is not None:
            sidecar_conditions.append("feature.window_start_time >= %s")
            sidecar_params.append(options.start_time_from)
        if options.end_time_to is not None:
            sidecar_conditions.append("feature.window_start_time < %s")
            sidecar_params.append(options.end_time_to)
    if options.start_time_from is not None or options.end_time_to is not None:
        # Evaluate once per lane on (feature_version, interval_code, window_start_time).
        # An empty date range otherwise makes filtered HNSW walk the whole index.
        intervals = options.candidate_intervals or (interval,)
        bounds = [
            "period.feature_version = %s",
            f"period.interval_code in ({_placeholders(len(intervals))})",
        ]
        sidecar_params.extend([FEATURE_VERSION, *(item.value for item in intervals)])
        if options.start_time_from is not None:
            bounds.append("period.window_start_time >= %s")
            sidecar_params.append(options.start_time_from)
        if options.end_time_to is not None:
            bounds.append("period.window_start_time < %s")
            sidecar_params.append(options.end_time_to)
        sidecar_conditions.append(
            f"exists (select 1 from {_price_feature_table_name(window_size)} period where {' and '.join(bounds)})"
        )
    feature_join = _v2_feature_join(window_size, channel, exact=exact)
    column = (
        "price_feature.price_embedding" if channel == "price" else "feature.embedding"
    )
    distance = f"{column} <-> %s::vector"
    if exact: distance = f"({distance}) + 0"  # fmt: skip # noqa: E701
    sql = f"""
        with price_candidates as materialized (
            select
                feature.market_symbol_id,
                feature.exchange,
                feature.market_type,
                feature.symbol,
                catalog.id as catalog_id,
                catalog.listing_id,
                coalesce(catalog.display_name, feature.symbol) as display_name,
                catalog.asset_class,
                catalog.instrument_type,
                catalog.product_form,
                catalog.data_provider,
                catalog.currency,
                feature.interval_code,
                feature.window_size,
                feature.window_start_time,
                feature.window_end_time,
                feature.feature_version,
                feature.embedding as feature_embedding,
                feature.price_change_pct,
                feature.volatility,
                feature.avg_quote_volume,
                feature.max_quote_volume,
                feature.total_quote_volume,
                feature.volume_spike_ratio,
                feature.volume_trend_slope,
                {distance} as vector_distance
            {feature_join}
            join market_symbol catalog on catalog.id = price_feature.market_symbol_id
            where {" and ".join(sidecar_conditions)}
            order by {distance}
            limit %s
        )
        select
            price_candidates.market_symbol_id,
            price_candidates.exchange,
            price_candidates.market_type,
            price_candidates.symbol,
            price_candidates.catalog_id,
            price_candidates.listing_id,
            price_candidates.display_name,
            price_candidates.asset_class,
            price_candidates.instrument_type,
            price_candidates.product_form,
            price_candidates.data_provider,
            price_candidates.currency,
            price_candidates.interval_code,
            price_candidates.window_size,
            price_candidates.window_start_time,
            price_candidates.window_end_time,
            price_candidates.feature_version,
            price_candidates.feature_embedding::text as feature_embedding,
            price_candidates.price_change_pct,
            price_candidates.volatility,
            price_candidates.avg_quote_volume,
            price_candidates.max_quote_volume,
            price_candidates.total_quote_volume,
            price_candidates.volume_spike_ratio,
            price_candidates.volume_trend_slope,
            price_candidates.vector_distance
        from price_candidates
        order by
            price_candidates.vector_distance,
            case when price_candidates.interval_code = %s then 0 else 1 end,
            price_candidates.market_symbol_id,
            price_candidates.interval_code,
            price_candidates.window_start_time
    """
    literal = _vector_literal(list(price_vector))
    return sql, (
        literal,
        FEATURE_VERSION,
        *sidecar_params,
        literal,
        limit,
        interval.value,
    )


def _v2_candidate_conditions(
    interval: CandleInterval,
    options: SearchOptions,
) -> tuple[list[str], list[Any]]:
    candidate_intervals = options.candidate_intervals or (interval,)
    sidecar_conditions = [
        "price_feature.feature_version = %s",
        (
            f"(price_feature.interval_code not in ({_placeholders(len(SUPPORTED_SHORT_INTERVALS))}) "
            "or (upper(price_feature.exchange) in "
            f"({_placeholders(len(SUPPORTED_SHORT_INTERVAL_EXCHANGES))}) "
            "and upper(price_feature.symbol) in "
            f"({_placeholders(len(SUPPORTED_SHORT_INTERVAL_SYMBOLS))}) "
            "and upper(price_feature.market_type) in "
            f"({_placeholders(len(SUPPORTED_SHORT_INTERVAL_MARKET_TYPES))})))"
        ),
        f"price_feature.interval_code in ({_placeholders(len(candidate_intervals))})",
    ]
    sidecar_params: list[Any] = [
        *(value.value for value in SUPPORTED_SHORT_INTERVALS),
        *SUPPORTED_SHORT_INTERVAL_EXCHANGES,
        *SUPPORTED_SHORT_INTERVAL_SYMBOLS,
        *SUPPORTED_SHORT_INTERVAL_MARKET_TYPES,
        *(value.value for value in candidate_intervals),
    ]

    exclusion = options.query_window_exclusion
    if exclusion is not None:
        sidecar_conditions.append(
            "not (upper(price_feature.symbol) = any(%s) "
            "and upper(price_feature.exchange) = %s "
            "and price_feature.interval_code = %s "
            "and price_feature.window_start_time < %s "
            "and price_feature.window_end_time > %s)"
        )
        sidecar_params.extend(
            [
                list(shape_symbol_aliases(exclusion.symbol, exclusion.exchange)),
                exclusion.exchange,
                exclusion.interval.value,
                exclusion.end_time,
                exclusion.start_time,
            ]
        )

    if options.market_types:
        sidecar_conditions.append(
            f"upper(price_feature.market_type) in ({_placeholders(len(options.market_types))})"
        )
        sidecar_params.extend(options.market_types)
    if options.start_time_from is not None:
        sidecar_conditions.append("price_feature.window_start_time >= %s")
        sidecar_params.append(options.start_time_from)
    if options.end_time_to is not None:
        sidecar_conditions.append("price_feature.window_end_time <= %s")
        sidecar_params.append(options.end_time_to)
    if options.exclude_symbols:
        sidecar_conditions.append(
            f"upper(price_feature.symbol) not in ({_placeholders(len(options.exclude_symbols))})"
        )
        sidecar_params.extend(options.exclude_symbols)
    if options.include_symbols:
        sidecar_conditions.append(
            f"upper(price_feature.symbol) in ({_placeholders(len(options.include_symbols))})"
        )
        sidecar_params.extend(options.include_symbols)
    classification_conditions, classification_params = _classification_filters(
        options, table_alias="catalog"
    )
    sidecar_conditions.extend(classification_conditions)
    sidecar_params.extend(classification_params)
    if options.min_avg_quote_volume is not None:
        sidecar_conditions.append("feature.avg_quote_volume >= %s")
        sidecar_params.append(options.min_avg_quote_volume)
    if options.min_max_quote_volume is not None:
        sidecar_conditions.append("feature.max_quote_volume >= %s")
        sidecar_params.append(options.min_max_quote_volume)
    if options.min_total_quote_volume is not None:
        sidecar_conditions.append("feature.total_quote_volume >= %s")
        sidecar_params.append(options.min_total_quote_volume)
    if options.min_volume_spike_ratio is not None:
        sidecar_conditions.append("feature.volume_spike_ratio >= %s")
        sidecar_params.append(options.min_volume_spike_ratio)
    return sidecar_conditions, sidecar_params
