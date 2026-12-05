from collections.abc import Iterator
from itertools import batched
from typing import Any

from app.candle_features.models import (
    FEATURE_VERSION,
    WindowFeature,
)
from app.market_data.intervals import interval_duration
from app.market_data.listings import candidate_listing_from_market
from app.market_data.models import Candle
from app.shared.enums import CandleInterval, SearchProfile
from app.shared.external_io import RepositoryInvalidResponse
from app.similarity_search.models import CandidateSegment


def _window_id(market_id, interval, start, size=None) -> str:
    suffix = f":{size}" if size is not None else ""
    return f"{market_id}:{interval}:{start.isoformat()}:{FEATURE_VERSION}{suffix}"


def _row_to_listing(row):
    return candidate_listing_from_market(
        symbol=row["symbol"],
        exchange=row.get("exchange"),
        market_type=row.get("market_type"),
        market_symbol_id=row["market_symbol_id"],
        listing_id=row.get("listing_id"),
        display_name=row.get("display_name"),
        asset_class=row.get("asset_class") or "unknown",
        instrument_type=row.get("instrument_type") or "unknown",
        product_form=row.get("product_form") or "unknown",
        data_provider=row.get("data_provider"),
        currency=row.get("currency"),
    )


def _row_to_candidate(
    row: dict[str, Any],
    candles: list[Candle],
    *,
    feature: WindowFeature | None = None,
) -> CandidateSegment:
    size = (
        row["window_size"]
        if feature is not None or row.get("feature_embedding")
        else None
    )
    return CandidateSegment(
        candidate_id=_window_id(
            row["market_symbol_id"],
            row["interval_code"],
            row["window_start_time"],
            size,
        ),
        listing=_row_to_listing(row),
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
        persisted_feature=feature or _persisted_feature(row),
    )


def _persisted_feature(row: dict[str, Any]) -> WindowFeature | None:
    serialized = row.get("feature_embedding")
    if serialized is None: return None  # fmt: skip # noqa: E701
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


def _iter_completed_candidate_candles(
    connection: Any, rows: list[dict[str, Any]]
) -> Iterator[list[Candle]]:
    # Large unnest joins can switch from per-listing index reads to a full candle scan.
    for batch in batched(rows, 64, strict=False):
        yield from _fetch_candidate_candles_batch(
            connection, list(batch), completed_only=True
        )


def _fetch_candidate_candles_batch(
    connection: Any,
    candidate_rows: list[dict[str, Any]],
    *,
    completed_only: bool = False,
) -> list[list[Candle]]:
    candles_by_candidate = [[] for _ in candidate_rows]
    if not candidate_rows: return candles_by_candidate  # fmt: skip # noqa: E701

    rows = connection.execute(
        f"""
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
         {"and candle.close_time < CURRENT_TIMESTAMP and candle.close_time > candle.open_time" if completed_only else ""}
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
    except KeyError, TypeError, ValueError: return False  # fmt: skip # noqa: E701
    if len(candles) != window_size: return False  # fmt: skip # noqa: E701
    step = interval_duration(interval)
    return all(
        candle.open_time == start_time + step * index
        for index, candle in enumerate(candles)
    )


def _optional_float(value: Any) -> float | None:
    if value is None: return None  # fmt: skip # noqa: E701
    return float(value)
