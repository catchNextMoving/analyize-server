import logging
from dataclasses import replace
from typing import Any

from app.adapters.postgres import PostgresConnectionFactory
from app.candle_features.models import (
    FEATURE_VERSION,
    WindowFeature,
)
from app.core.deadline import current_request_id
from app.shared.enums import CandleInterval
from app.similarity_search.adapters.postgres_filters import (
    _classification_filters,
    _feature_table_name,
    _placeholders,
    _vector_literal,
)
from app.similarity_search.adapters.postgres_rows import (
    _fetch_candidate_candles_batch,
    _is_complete_candidate_window,
    _row_to_candidate,
)
from app.similarity_search.candidate_policy import passes_candidate_filters
from app.similarity_search.models import CandidateSegment, SearchOptions
from app.similarity_search.policy import (
    SUPPORTED_SHORT_INTERVAL_EXCHANGES,
    SUPPORTED_SHORT_INTERVAL_MARKET_TYPES,
    SUPPORTED_SHORT_INTERVAL_SYMBOLS,
    SUPPORTED_SHORT_INTERVALS,
)
from app.similarity_search.ports import (
    FeatureTableNotFoundError,
)

logger = logging.getLogger(__name__)


class PostgresCandidateSearchRepository:
    def __init__(self, connection_factory: PostgresConnectionFactory) -> None:
        self.connection_factory = connection_factory

    def search(
        self,
        query_feature: WindowFeature,
        interval: CandleInterval,
        options: SearchOptions,
    ) -> list[CandidateSegment]:
        options = replace(options, query_window_exclusion=None)
        table_name = _feature_table_name(query_feature.window_size)
        vector_literal = _vector_literal(query_feature.vector)
        candidate_intervals = options.candidate_intervals or (interval,)
        short_interval_placeholders = _placeholders(len(SUPPORTED_SHORT_INTERVALS))
        short_exchange_placeholders = _placeholders(
            len(SUPPORTED_SHORT_INTERVAL_EXCHANGES)
        )
        short_symbol_placeholders = _placeholders(len(SUPPORTED_SHORT_INTERVAL_SYMBOLS))
        short_market_type_placeholders = _placeholders(
            len(SUPPORTED_SHORT_INTERVAL_MARKET_TYPES)
        )
        conditions = [
            "feature_version = %s",
            f"(interval_code not in ({short_interval_placeholders}) or "
            f"(upper(exchange) in ({short_exchange_placeholders}) "
            f"and upper(symbol) in ({short_symbol_placeholders}) "
            f"and upper(market_type) in ({short_market_type_placeholders})))",
        ]
        filter_params: list[Any] = [
            *(interval.value for interval in SUPPORTED_SHORT_INTERVALS),
            *SUPPORTED_SHORT_INTERVAL_EXCHANGES,
            *SUPPORTED_SHORT_INTERVAL_SYMBOLS,
            *SUPPORTED_SHORT_INTERVAL_MARKET_TYPES,
        ]

        placeholders = ", ".join(["%s"] * len(candidate_intervals))
        conditions.append(f"interval_code in ({placeholders})")
        filter_params.extend(interval.value for interval in candidate_intervals)

        if options.market_types:
            market_placeholders = ", ".join(["%s"] * len(options.market_types))
            conditions.append(f"upper(market_type) in ({market_placeholders})")
            filter_params.extend(options.market_types)
        classification_conditions, classification_params = _classification_filters(
            options
        )
        conditions.extend(classification_conditions)
        filter_params.extend(classification_params)
        if options.start_time_from is not None:
            conditions.append("window_start_time >= %s")
            filter_params.append(options.start_time_from)
        if options.end_time_to is not None:
            conditions.append("window_end_time <= %s")
            filter_params.append(options.end_time_to)
        if options.exclude_symbols:
            exclude_placeholders = ", ".join(["%s"] * len(options.exclude_symbols))
            conditions.append(f"upper(symbol) not in ({exclude_placeholders})")
            filter_params.extend(options.exclude_symbols)
        if options.include_symbols:
            include_placeholders = ", ".join(["%s"] * len(options.include_symbols))
            conditions.append(f"upper(symbol) in ({include_placeholders})")
            filter_params.extend(options.include_symbols)
        if options.min_avg_quote_volume is not None:
            conditions.append("avg_quote_volume >= %s")
            filter_params.append(options.min_avg_quote_volume)
        if options.min_max_quote_volume is not None:
            conditions.append("max_quote_volume >= %s")
            filter_params.append(options.min_max_quote_volume)
        if options.min_total_quote_volume is not None:
            conditions.append("total_quote_volume >= %s")
            filter_params.append(options.min_total_quote_volume)
        if options.min_volume_spike_ratio is not None:
            conditions.append("volume_spike_ratio >= %s")
            filter_params.append(options.min_volume_spike_ratio)

        sql = f"""
            select
                market_symbol_id,
                exchange,
                market_type,
                symbol,
                listing_id,
                coalesce(display_name, symbol) as display_name,
                asset_class,
                instrument_type,
                product_form,
                data_provider,
                currency,
                interval_code,
                window_size,
                window_start_time,
                window_end_time,
                price_change_pct,
                volatility,
                avg_quote_volume,
                max_quote_volume,
                total_quote_volume,
                volume_spike_ratio,
                volume_trend_slope,
                embedding <-> %s::vector as vector_distance
            from (
                select feature.*, catalog.asset_class, catalog.instrument_type,
                       catalog.product_form, catalog.listing_id, catalog.display_name,
                       catalog.data_provider, catalog.currency
                from {table_name} feature
                join market_symbol catalog on catalog.id = feature.market_symbol_id
            ) candidate_feature
            where {" and ".join(conditions)}
            order by
                embedding <-> %s::vector,
                case when interval_code = %s then 0 else 1 end,
                market_symbol_id, interval_code, window_start_time
            limit %s offset %s
        """

        def read(connection: Any) -> list[CandidateSegment]:
            candidates: list[CandidateSegment] = []
            incomplete_candidate_count = 0
            page_size = options.candidate_pool_size
            offset = 0
            while len(candidates) < options.candidate_pool_size:
                params = [
                    vector_literal,
                    FEATURE_VERSION,
                    *filter_params,
                    vector_literal,
                    interval.value,
                    page_size,
                    offset,
                ]
                try:
                    rows = connection.execute(sql, tuple(params)).fetchall()
                except Exception as exc:
                    if getattr(exc, "sqlstate", None) == "42P01":
                        raise FeatureTableNotFoundError(table_name) from exc
                    raise
                if not rows:
                    break

                candidate_candles = _fetch_candidate_candles_batch(connection, rows)
                for index, row in enumerate(rows):
                    candles = candidate_candles[index]
                    if not _is_complete_candidate_window(row, candles):
                        incomplete_candidate_count += 1
                        continue
                    candidate = _row_to_candidate(row, candles)
                    if passes_candidate_filters(candidate, options):
                        candidates.append(candidate)

                offset += len(rows)
                if len(rows) < page_size:
                    break
            if incomplete_candidate_count:
                logger.warning(
                    "incomplete candidate candle windows excluded",
                    extra={
                        "request_id": current_request_id(),
                        "failure_stage": "candidate_candle_retrieval",
                        "excluded_candidate_count": incomplete_candidate_count,
                    },
                )
            return candidates[: options.candidate_pool_size]

        return self.connection_factory.run_read(
            read,
            operation_name="candidate_search",
        )
