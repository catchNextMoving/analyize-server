import logging
from dataclasses import replace
from typing import Any

from app.adapters.postgres import PostgresConnectionFactory
from app.core.deadline import current_request_id
from app.market_data.intervals import interval_duration
from app.market_data.listings import candidate_listing_from_market
from app.market_data.models import Candle
from app.patterns.models import FEATURE_VERSION, SUPPORTED_WINDOW_SIZES, WindowFeature
from app.shared.enums import CandleInterval, SearchProfile
from app.shared.external_io import RepositoryInvalidResponse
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
    SearchIndexNotReadyError,
)
from app.similarity_search.retrieval_policy import (
    RETRIEVAL_OVERFETCH,
    fuse_rows,
    lane_row_budget,
    resampled_query,
    retrieval_targets,
)

logger = logging.getLogger(__name__)


class PostgresCandidateSearchRepository:
    def __init__(
        self,
        connection_factory: PostgresConnectionFactory,
        *,
        pipeline_version: str = "v1",
    ) -> None:
        if pipeline_version not in {"v1", "v2"}:
            raise ValueError("pipeline_version must be v1 or v2")
        self.connection_factory = connection_factory
        self.pipeline_version = pipeline_version

    def search(
        self,
        query_feature: WindowFeature,
        interval: CandleInterval,
        options: SearchOptions,
    ) -> list[CandidateSegment]:
        if self.pipeline_version == "v2":
            return self._search_v2(query_feature, interval, options)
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
        if options.asset_classes:
            asset_placeholders = ", ".join(["%s"] * len(options.asset_classes))
            conditions.append(
                "lower(coalesce(catalog_json ->> 'asset_class', "
                "case when upper(exchange) in ('BINANCE', 'BYBIT', 'OKX', 'UPBIT', 'BITHUMB', 'COINBASE') "
                f"then 'crypto' else 'unknown' end)) in ({asset_placeholders})"
            )
            filter_params.extend(options.asset_classes)
        if options.instrument_types:
            instrument_placeholders = ", ".join(["%s"] * len(options.instrument_types))
            conditions.append(
                "lower(coalesce(catalog_json ->> 'instrument_type', "
                "case upper(market_type) "
                "when 'SPOT' then 'spot_pair' "
                "when 'USD_M_FUTURES' then 'perpetual_future' "
                "when 'COIN_M_FUTURES' then 'futures_contract' "
                f"else 'unknown' end)) in ({instrument_placeholders})"
            )
            filter_params.extend(options.instrument_types)
        if options.product_forms:
            product_form_placeholders = ", ".join(["%s"] * len(options.product_forms))
            conditions.append(
                "lower(coalesce(catalog_json ->> 'product_form', "
                "case upper(market_type) "
                "when 'SPOT' then 'cash' "
                "when 'USD_M_FUTURES' then 'derivative' "
                "when 'COIN_M_FUTURES' then 'derivative' "
                f"else 'unknown' end)) in ({product_form_placeholders})"
            )
            filter_params.extend(
                product_form.value for product_form in options.product_forms
            )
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
                catalog_json ->> 'listing_id' as listing_id,
                coalesce(catalog_json ->> 'display_name', symbol) as display_name,
                catalog_json ->> 'asset_class' as asset_class,
                catalog_json ->> 'instrument_type' as instrument_type,
                catalog_json ->> 'product_form' as product_form,
                catalog_json ->> 'data_provider' as data_provider,
                catalog_json ->> 'currency' as currency,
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
                select feature.*, to_jsonb(catalog) as catalog_json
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

        with self.connection_factory.connect() as connection:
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
                    candidate = self._row_to_candidate(row, candles)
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

    def _search_v2(
        self,
        query_feature: WindowFeature,
        interval: CandleInterval,
        options: SearchOptions,
    ) -> list[CandidateSegment]:
        intervals = options.candidate_intervals or (interval,)
        targets = retrieval_targets(query_feature, intervals)
        if not targets:
            return []
        per_lane_limit = lane_row_budget(options.candidate_pool_size, len(targets))

        with self.connection_factory.connect() as connection:
            lanes: list[list[dict[str, Any]]] = []
            for window_size, target_intervals in targets:
                effective_options = replace(
                    options,
                    candidate_intervals=target_intervals,
                )
                query = resampled_query(query_feature, window_size)
                sql, params = _v2_sidecar_query(
                    window_size,
                    query.vector[::4],
                    interval,
                    effective_options,
                    per_lane_limit,
                )
                try:
                    lanes.append(connection.execute(sql, params).fetchall())
                except Exception as exc:
                    if getattr(exc, "sqlstate", None) in {"42P01", "42703"}:
                        raise SearchIndexNotReadyError(
                            f"V2 sidecar {_price_feature_table_name(window_size)} is not ready"
                        ) from exc
                    raise

            rows = fuse_rows(
                lanes,
                options.candidate_pool_size * RETRIEVAL_OVERFETCH,
            )
            candidate_candles = _fetch_candidate_candles_batch(connection, rows)
            candidates: list[CandidateSegment] = []
            incomplete_candidate_count = 0
            for index, row in enumerate(rows):
                candles = candidate_candles[index]
                if not _is_complete_candidate_window(row, candles):
                    incomplete_candidate_count += 1
                    continue
                candidate = self._row_to_candidate(row, candles)
                if passes_candidate_filters(candidate, options):
                    candidates.append(candidate)
                    if len(candidates) >= options.candidate_pool_size:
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
            return candidates

    def _row_to_candidate(
        self,
        row: dict[str, Any],
        candles: list[Candle],
    ) -> CandidateSegment:
        v2_suffix = f":{row['window_size']}" if row.get("feature_embedding") else ""
        return CandidateSegment(
            candidate_id=(
                f"{row['market_symbol_id']}:{row['interval_code']}:"
                f"{row['window_start_time'].isoformat()}:{FEATURE_VERSION}{v2_suffix}"
            ),
            listing=candidate_listing_from_market(
                symbol=row["symbol"],
                exchange=row.get("exchange"),
                market_type=row.get("market_type"),
                market_symbol_id=row["market_symbol_id"],
                listing_id=row.get("listing_id"),
                display_name=row.get("display_name"),
                asset_class=row.get("asset_class"),
                instrument_type=row.get("instrument_type"),
                product_form=row.get("product_form"),
                data_provider=row.get("data_provider"),
                currency=row.get("currency"),
            ),
            interval=CandleInterval(row["interval_code"]),
            search_profile=SearchProfile.FIXED_WINDOW,
            window_size=row["window_size"],
            start_time=row["window_start_time"],
            end_time=row["window_end_time"],
            vector_distance=float(row["vector_distance"]),
            candles=candles,
            price_change_pct=_optional_float(row.get("price_change_pct")),
            volatility=_optional_float(row.get("volatility")),
            avg_quote_volume=_optional_float(row.get("avg_quote_volume")),
            max_quote_volume=_optional_float(row.get("max_quote_volume")),
            total_quote_volume=_optional_float(row.get("total_quote_volume")),
            volume_spike_ratio=_optional_float(row.get("volume_spike_ratio")),
            volume_trend_slope=_optional_float(row.get("volume_trend_slope")),
            persisted_feature=_persisted_feature(row),
        )


def _feature_table_name(window_size: int) -> str:
    return {
        12: "chart_window_feature_fixed_12",
        24: "chart_window_feature_fixed_24",
        48: "chart_window_feature_fixed_48",
        72: "chart_window_feature_fixed_72",
        96: "chart_window_feature_fixed_96",
        120: "chart_window_feature_fixed_120",
        144: "chart_window_feature_fixed_144",
    }[window_size]


def _price_feature_table_name(window_size: int) -> str:
    if window_size not in SUPPORTED_WINDOW_SIZES:
        raise ValueError(f"unsupported window_size: {window_size}")
    return f"chart_window_price_feature_v2_{window_size}"


def _placeholders(value_count: int) -> str:
    return ", ".join(["%s"] * value_count)


def _vector_literal(values: list[float]) -> str:
    return "[" + ",".join(str(float(value)) for value in values) + "]"


def _v2_sidecar_query(
    window_size: int,
    price_vector: tuple[float, ...],
    interval: CandleInterval,
    options: SearchOptions,
    limit: int,
) -> tuple[str, tuple[Any, ...]]:
    sidecar_conditions, sidecar_params = _v2_candidate_conditions(interval, options)
    sidecar_table = _price_feature_table_name(window_size)
    fixed_table = _feature_table_name(window_size)
    distance = "price_feature.price_embedding <-> %s::vector"
    sql = f"""
        with price_candidates as materialized (
            select
                feature.market_symbol_id,
                feature.exchange,
                feature.market_type,
                feature.symbol,
                catalog.id as catalog_id,
                catalog_json ->> 'listing_id' as listing_id,
                coalesce(catalog_json ->> 'display_name', feature.symbol) as display_name,
                catalog_json ->> 'asset_class' as asset_class,
                catalog_json ->> 'instrument_type' as instrument_type,
                catalog_json ->> 'product_form' as product_form,
                catalog_json ->> 'data_provider' as data_provider,
                catalog_json ->> 'currency' as currency,
                feature.interval_code,
                feature.window_size,
                feature.window_start_time,
                feature.window_end_time,
                feature.feature_version,
                feature.embedding::text as feature_embedding,
                feature.price_change_pct,
                feature.volatility,
                feature.avg_quote_volume,
                feature.max_quote_volume,
                feature.total_quote_volume,
                feature.volume_spike_ratio,
                feature.volume_trend_slope,
                {distance} as vector_distance
            from {sidecar_table} price_feature
            join {fixed_table} feature
              on feature.market_symbol_id = price_feature.market_symbol_id
             and feature.interval_code = price_feature.interval_code
             and feature.window_start_time = price_feature.window_start_time
             and feature.feature_version = price_feature.feature_version
            join market_symbol catalog on catalog.id = price_feature.market_symbol_id
            cross join lateral (select to_jsonb(catalog) as catalog_json) catalog_document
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
            price_candidates.feature_embedding,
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
    if options.asset_classes:
        sidecar_conditions.append(
            "lower(coalesce(catalog_json ->> 'asset_class', "
            "case when upper(price_feature.exchange) in "
            "('BINANCE', 'BYBIT', 'OKX', 'UPBIT', 'BITHUMB', 'COINBASE') "
            f"then 'crypto' else 'unknown' end)) in ({_placeholders(len(options.asset_classes))})"
        )
        sidecar_params.extend(options.asset_classes)
    if options.instrument_types:
        sidecar_conditions.append(
            "lower(coalesce(catalog_json ->> 'instrument_type', "
            "case upper(price_feature.market_type) "
            "when 'SPOT' then 'spot_pair' "
            "when 'USD_M_FUTURES' then 'perpetual_future' "
            "when 'COIN_M_FUTURES' then 'futures_contract' "
            f"else 'unknown' end)) in ({_placeholders(len(options.instrument_types))})"
        )
        sidecar_params.extend(options.instrument_types)
    if options.product_forms:
        sidecar_conditions.append(
            "lower(coalesce(catalog_json ->> 'product_form', "
            "case upper(price_feature.market_type) "
            "when 'SPOT' then 'cash' "
            "when 'USD_M_FUTURES' then 'derivative' "
            "when 'COIN_M_FUTURES' then 'derivative' "
            f"else 'unknown' end)) in ({_placeholders(len(options.product_forms))})"
        )
        sidecar_params.extend(value.value for value in options.product_forms)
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


def _persisted_feature(row: dict[str, Any]) -> WindowFeature | None:
    serialized = row.get("feature_embedding")
    if serialized is None:
        return None
    try:
        if isinstance(serialized, str):
            values = [
                float(value)
                for value in serialized.strip()
                .removeprefix("[")
                .removesuffix("]")
                .split(",")
                if value
            ]
        else:
            values = [float(value) for value in serialized]
        return WindowFeature(
            window_size=int(row["window_size"]),
            dimension=len(values),
            feature_version=str(row["feature_version"]),
            vector=values,
        )
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise RepositoryInvalidResponse(
            "candidate repository returned an invalid fixed feature embedding"
        ) from exc


def _fetch_candidate_candles_batch(
    connection: Any,
    candidate_rows: list[dict[str, Any]],
) -> list[list[Candle]]:
    candles_by_candidate = [[] for _ in candidate_rows]
    if not candidate_rows:
        return candles_by_candidate

    rows = connection.execute(
        """
        with candidate_windows as (
            select
                market_symbol_id,
                interval_code,
                window_start_time,
                window_end_time,
                candidate_index
            from unnest(
                %s::bigint[],
                %s::text[],
                %s::timestamptz[],
                %s::timestamptz[]
            ) with ordinality as candidate_window(
                market_symbol_id,
                interval_code,
                window_start_time,
                window_end_time,
                candidate_index
            )
        )
        select
            candidate_windows.candidate_index,
            candle.open_time,
            candle.close_time,
            candle.open_price,
            candle.high_price,
            candle.low_price,
            candle.close_price,
            candle.volume,
            candle.quote_asset_volume
        from candidate_windows
        join kline_candle candle
          on candle.market_symbol_id = candidate_windows.market_symbol_id
         and candle.interval_code = candidate_windows.interval_code
         and candle.open_time >= candidate_windows.window_start_time
         and candle.open_time < candidate_windows.window_end_time
        order by candidate_windows.candidate_index, candle.open_time
        """,
        (
            [row["market_symbol_id"] for row in candidate_rows],
            [row["interval_code"] for row in candidate_rows],
            [row["window_start_time"] for row in candidate_rows],
            [row["window_end_time"] for row in candidate_rows],
        ),
    ).fetchall()

    try:
        for row in rows:
            candidate_index = int(row["candidate_index"]) - 1
            candles_by_candidate[candidate_index].append(
                Candle(
                    open_time=row["open_time"],
                    close_time=row["close_time"],
                    open=float(row["open_price"]),
                    high=float(row["high_price"]),
                    low=float(row["low_price"]),
                    close=float(row["close_price"]),
                    volume=float(row["volume"] or 0.0),
                    quote_volume=(
                        float(row["quote_asset_volume"])
                        if row["quote_asset_volume"] is not None
                        else None
                    ),
                )
            )
    except (IndexError, KeyError, TypeError, ValueError, OverflowError) as exc:
        raise RepositoryInvalidResponse(
            "candidate repository returned an invalid candle row"
        ) from exc
    return candles_by_candidate


def _is_complete_candidate_window(
    row: dict[str, Any],
    candles: list[Candle],
) -> bool:
    try:
        window_size = int(row["window_size"])
        interval = CandleInterval(row["interval_code"])
        start_time = row["window_start_time"]
    except KeyError, TypeError, ValueError:
        return False
    if len(candles) != window_size:
        return False
    step = interval_duration(interval)
    return all(
        candle.open_time == start_time + step * index
        for index, candle in enumerate(candles)
    )


def _optional_float(value: Any) -> float | None:
    if value is None:
        return None
    return float(value)
