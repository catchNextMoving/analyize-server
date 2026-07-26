from datetime import datetime, timedelta, timezone
from statistics import mean
from typing import Any

from app.domain.enums import CandleInterval, SearchProfile
from app.domain.models import CandidateSegment, Candle, FEATURE_VERSION, SearchOptions, WindowFeature
from app.features.candle_window import build_candle_window_feature
from app.repositories.postgres import PostgresConnectionFactory
from app.repositories.market_data import build_fixture_candles
from app.search.similarity import l2_distance


class CandidateSearchRepository:
    def search(
        self,
        query_feature: WindowFeature,
        interval: CandleInterval,
        options: SearchOptions,
    ) -> list[CandidateSegment]:
        raise NotImplementedError


class FeatureTableNotFoundError(RuntimeError):
    pass


class InMemoryCandidateSearchRepository(CandidateSearchRepository):
    """Development adapter that mirrors the future pgvector repository contract."""

    def search(
        self,
        query_feature: WindowFeature,
        interval: CandleInterval,
        options: SearchOptions,
    ) -> list[CandidateSegment]:
        candidate_intervals = options.candidate_intervals or (interval,)
        candidates = []
        for candidate_interval in candidate_intervals:
            candidates.extend(
                [
                    self._candidate("fixture-btc-2024-01", "BTCUSDT", candidate_interval, query_feature.window_size, 0.95, 0.7),
                    self._candidate("fixture-eth-2024-03", "ETHUSDT", candidate_interval, query_feature.window_size, 0.75, 1.2),
                    self._candidate("fixture-btc-2023-11", "BTCUSDT", candidate_interval, query_feature.window_size, -0.15, 1.8),
                ]
            )
        scored_candidates = [
            self._with_distance(candidate, query_feature)
            for candidate in candidates
        ]
        filtered = [
            candidate
            for candidate in scored_candidates
            if _passes_filters(candidate, options)
        ]
        return sorted(filtered, key=lambda candidate: candidate.vector_distance)[: options.candidate_pool_size]

    def _candidate(
        self,
        candidate_id: str,
        symbol: str,
        interval: CandleInterval,
        window_size: int,
        drift: float,
        wave: float,
    ) -> CandidateSegment:
        candles = build_fixture_candles(
            symbol=symbol,
            interval=interval,
            start_time=datetime(2023, 1, 1, tzinfo=timezone.utc) + timedelta(days=len(candidate_id)),
            count=window_size,
            drift=drift,
            wave=wave,
        )
        return CandidateSegment(
            candidate_id=candidate_id,
            symbol=symbol,
            interval=interval,
            search_profile=SearchProfile.FIXED_WINDOW,
            window_size=window_size,
            start_time=candles[0].open_time,
            end_time=candles[-1].close_time,
            vector_distance=0.0,
            candles=candles,
            market_type="USD_M_FUTURES",
            **_quote_volume_metadata(candles),
        )

    def _with_distance(
        self,
        candidate: CandidateSegment,
        query_feature: WindowFeature,
    ) -> CandidateSegment:
        feature = build_candle_window_feature(candidate.candles, window_size=query_feature.window_size)
        return CandidateSegment(
            candidate_id=candidate.candidate_id,
            symbol=candidate.symbol,
            interval=candidate.interval,
            search_profile=candidate.search_profile,
            window_size=candidate.window_size,
            start_time=candidate.start_time,
            end_time=candidate.end_time,
            vector_distance=l2_distance(query_feature.vector, feature.vector),
            candles=candidate.candles,
            market_type=candidate.market_type,
            price_change_pct=candidate.price_change_pct,
            volatility=candidate.volatility,
            avg_quote_volume=candidate.avg_quote_volume,
            max_quote_volume=candidate.max_quote_volume,
            total_quote_volume=candidate.total_quote_volume,
            volume_spike_ratio=candidate.volume_spike_ratio,
            volume_trend_slope=candidate.volume_trend_slope,
        )


def _passes_filters(candidate: CandidateSegment, options: SearchOptions) -> bool:
    if options.include_symbols and candidate.symbol not in options.include_symbols:
        return False
    if candidate.symbol in options.exclude_symbols:
        return False
    if options.market_types and (candidate.market_type or "").upper() not in options.market_types:
        return False
    if options.start_time_from and candidate.start_time < options.start_time_from:
        return False
    if options.end_time_to and candidate.end_time > options.end_time_to:
        return False
    if not _passes_min(candidate.avg_quote_volume, options.min_avg_quote_volume):
        return False
    if not _passes_min(candidate.max_quote_volume, options.min_max_quote_volume):
        return False
    if not _passes_min(candidate.total_quote_volume, options.min_total_quote_volume):
        return False
    if not _passes_min(candidate.volume_spike_ratio, options.min_volume_spike_ratio):
        return False
    return True


def _passes_min(value: float | None, threshold: float | None) -> bool:
    if threshold is None:
        return True
    return value is not None and value >= threshold


class PostgresCandidateSearchRepository(CandidateSearchRepository):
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
        conditions = [
            "feature_version = %s",
        ]
        filter_params: list[Any] = []

        placeholders = ", ".join(["%s"] * len(candidate_intervals))
        conditions.append(f"interval_code in ({placeholders})")
        filter_params.extend(interval.value for interval in candidate_intervals)

        if options.market_types:
            market_placeholders = ", ".join(["%s"] * len(options.market_types))
            conditions.append(f"upper(market_type) in ({market_placeholders})")
            filter_params.extend(options.market_types)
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
                market_type,
                symbol,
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
            from {table_name}
            where {" and ".join(conditions)}
            order by embedding <-> %s::vector
            limit %s
        """
        params = [
            vector_literal,
            FEATURE_VERSION,
            *filter_params,
            vector_literal,
            options.candidate_pool_size,
        ]

        with self.connection_factory.connect() as connection:
            try:
                rows = connection.execute(sql, tuple(params)).fetchall()
            except Exception as exc:
                if getattr(exc, "sqlstate", None) == "42P01":
                    raise FeatureTableNotFoundError(table_name) from exc
                raise
            candidate_candles = _fetch_candidate_candles_batch(connection, rows)
            candidates = [
                self._row_to_candidate(row, candidate_candles[index])
                for index, row in enumerate(rows)
            ]
            return [candidate for candidate in candidates if candidate.candles]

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
            symbol=row["symbol"],
            interval=CandleInterval(row["interval_code"]),
            search_profile=SearchProfile.FIXED_WINDOW,
            window_size=row["window_size"],
            start_time=row["window_start_time"],
            end_time=row["window_end_time"],
            vector_distance=float(row["vector_distance"]),
            candles=candles,
            market_type=row.get("market_type"),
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
                quote_volume=float(row["quote_asset_volume"] or 0.0),
            )
        )
    return candles_by_candidate


def _optional_float(value: Any) -> float | None:
    if value is None:
        return None
    return float(value)


def _quote_volume_metadata(candles: list[Candle]) -> dict[str, float]:
    quote_volumes = [candle.quote_volume or candle.volume for candle in candles]
    if not quote_volumes:
        return {
            "avg_quote_volume": 0.0,
            "max_quote_volume": 0.0,
            "total_quote_volume": 0.0,
            "volume_spike_ratio": 0.0,
            "volume_trend_slope": 0.0,
        }
    avg_quote_volume = mean(quote_volumes)
    return {
        "avg_quote_volume": float(avg_quote_volume),
        "max_quote_volume": float(max(quote_volumes)),
        "total_quote_volume": float(sum(quote_volumes)),
        "volume_spike_ratio": float(max(quote_volumes) / avg_quote_volume) if avg_quote_volume > 0 else 0.0,
        "volume_trend_slope": float(_linear_slope(quote_volumes)),
    }


def _linear_slope(values: list[float]) -> float:
    if len(values) < 2:
        return 0.0
    x_mean = (len(values) - 1) / 2
    y_mean = mean(values)
    numerator = sum((index - x_mean) * (value - y_mean) for index, value in enumerate(values))
    denominator = sum((index - x_mean) ** 2 for index in range(len(values)))
    return numerator / denominator if denominator else 0.0
