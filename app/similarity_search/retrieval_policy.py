"""Bounded deterministic retrieval policy for V2 sidecar search."""

from dataclasses import replace
from itertools import zip_longest
from math import ceil, log, sqrt
from statistics import mean, pstdev
from typing import Any

from app.market_data.intervals import interval_duration
from app.market_data.models import Candle
from app.patterns.encoding import build_candle_window_feature, resample_series
from app.patterns.models import (
    PER_CANDLE_FEATURE_COUNT,
    SUPPORTED_WINDOW_SIZES,
    WINDOW_STRIDES,
    WindowFeature,
)
from app.shared.enums import CandleInterval
from app.shared.numeric import linear_slope
from app.similarity_search.candidate_policy import passes_candidate_filters
from app.similarity_search.models import CandidateSegment, SearchOptions

MAX_WINDOW_LANES = 3
RETRIEVAL_OVERFETCH = 2


def candidate_window_sizes(query_feature: WindowFeature) -> tuple[int, ...]:
    source_size = query_feature.window_size
    nearby = sorted(
        (size for size in SUPPORTED_WINDOW_SIZES if 0.75 <= size / source_size <= 1.34),
        key=lambda size: (abs(size - source_size), size),
    )
    return tuple(nearby[:MAX_WINDOW_LANES])


def retrieval_targets(
    query_feature: WindowFeature,
    intervals: tuple[CandleInterval, ...],
) -> tuple[tuple[int, tuple[CandleInterval, ...]], ...]:
    return tuple((size, intervals) for size in candidate_window_sizes(query_feature))


def resampled_query(query_feature: WindowFeature, window_size: int) -> WindowFeature:
    columns = [
        resample_series(
            list(query_feature.vector[channel::PER_CANDLE_FEATURE_COUNT]),
            window_size,
        )
        for channel in range(PER_CANDLE_FEATURE_COUNT)
    ]
    return WindowFeature(
        window_size=window_size,
        dimension=window_size * PER_CANDLE_FEATURE_COUNT,
        feature_version=query_feature.feature_version,
        vector=[
            value
            for index in range(window_size)
            for value in (column[index] for column in columns)
        ],
    )


def lane_row_budget(pool_size: int, lane_count: int) -> int:
    return ceil(RETRIEVAL_OVERFETCH * pool_size / lane_count)


def row_identity(row: dict[str, Any]) -> tuple[Any, ...]:
    return (
        row["market_symbol_id"],
        row["interval_code"],
        row["window_start_time"],
        row["feature_version"],
        row["window_size"],
    )


def fuse_rows(lanes: list[list[dict[str, Any]]], limit: int) -> list[dict[str, Any]]:
    """Fuse by within-lane rank; distances across dimensions are incomparable."""

    selected: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for rank_rows in zip_longest(*lanes):
        for row in rank_rows:
            if row is None:
                continue
            identity = row_identity(row)
            if identity in seen:
                continue
            seen.add(identity)
            selected.append(row)
            if len(selected) >= limit:
                return selected
    return selected


def price_distance(query: WindowFeature, candidate: WindowFeature) -> float:
    expected = resample_series(list(query.vector[::4]), candidate.window_size)
    actual = candidate.vector[::4]
    return sqrt(
        sum((left - right) ** 2 for left, right in zip(expected, actual, strict=True))
        / len(actual)
    )


def candle_metadata(candles: list[Candle]) -> dict[str, float | None]:
    quotes = [
        float(candle.quote_volume)
        for candle in candles
        if candle.quote_volume is not None
    ]
    metadata: dict[str, float | None] = {
        "price_change_pct": candles[-1].close / candles[0].close - 1,
        "volatility": pstdev(
            [
                log(right.close / left.close)
                for left, right in zip(candles, candles[1:], strict=False)
            ]
        )
        if len(candles) > 1
        else 0.0,
        "avg_quote_volume": None,
        "max_quote_volume": None,
        "total_quote_volume": None,
        "volume_spike_ratio": None,
        "volume_trend_slope": None,
    }
    if len(quotes) == len(candles):
        avg = mean(quotes)
        metadata.update(
            avg_quote_volume=avg,
            max_quote_volume=max(quotes),
            total_quote_volume=sum(quotes),
            volume_spike_ratio=max(quotes) / avg if avg > 0 else 0.0,
            volume_trend_slope=linear_slope([value / avg for value in quotes])
            if avg > 0
            else 0.0,
        )
    return metadata


def refined_candidates(
    seed: CandidateSegment,
    halo: list[Candle],
    query_feature: WindowFeature,
    options: SearchOptions,
) -> list[CandidateSegment]:
    """Retain the seed plus its best valid nearby start; never bridge missing bars."""
    step = interval_duration(seed.interval)
    radius = WINDOW_STRIDES[seed.window_size] // 2
    by_time = {candle.open_time: candle for candle in halo}
    valid = []
    for offset in range(-radius, radius + 1):
        start = seed.start_time + offset * step
        candles = [
            by_time.get(start + index * step) for index in range(seed.window_size)
        ]
        if any(candle is None for candle in candles):
            continue
        end = candles[-1].close_time
        candidate = replace(
            seed,
            candidate_id=f"{seed.listing.listing_id}:{seed.interval.value}:{start.isoformat()}:{seed.window_size}:{query_feature.feature_version}",
            start_time=start,
            end_time=end,
            candles=candles,
            vector_distance=price_distance(
                query_feature, build_candle_window_feature(candles, seed.window_size)
            ),
            persisted_feature=(
                seed.persisted_feature
                if offset == 0
                else build_candle_window_feature(candles, seed.window_size)
            ),
            **candle_metadata(candles),
        )
        if passes_candidate_filters(candidate, options):
            valid.append((offset, candidate))
    if not valid:
        return []
    original = next((candidate for offset, candidate in valid if offset == 0), None)
    best = min(
        valid, key=lambda item: (item[1].vector_distance, abs(item[0]), item[0])
    )[1]
    return (
        [original, best]
        if original is not None and best.start_time != original.start_time
        else [best]
    )
