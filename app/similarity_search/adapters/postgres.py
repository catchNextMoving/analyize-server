import logging
from typing import Any

from app.adapters.postgres import PostgresConnectionFactory
from app.core.deadline import current_request_id
from app.market_data.intervals import interval_duration
from app.market_data.listings import candidate_listing_from_market
from app.market_data.models import Candle
from app.patterns.models import FEATURE_VERSION, WindowFeature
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
from app.similarity_search.ports import FeatureTableNotFoundError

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

        return self.connection_factory.run_read(
            read,
            operation_name="candidate_search",
        )

    def _row_to_candidate(
        self,
        row: dict[str, Any],
        candles: list[Candle],
    ) -> CandidateSegment:
        return CandidateSegment(
            candidate_id=(
                f"{row['market_symbol_id']}:{row['interval_code']}:"
                f"{row['window_start_time'].isoformat()}:{FEATURE_VERSION}"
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


def _placeholders(value_count: int) -> str:
    return ", ".join(["%s"] * value_count)


def _vector_literal(values: list[float]) -> str:
    return "[" + ",".join(str(float(value)) for value in values) + "]"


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
