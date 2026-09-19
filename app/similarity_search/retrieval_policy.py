"""Bounded deterministic retrieval policy for V2 sidecar search."""

from itertools import zip_longest
from math import ceil
from typing import Any

from app.patterns.encoding import resample_series
from app.patterns.models import (
    PER_CANDLE_FEATURE_COUNT,
    SUPPORTED_WINDOW_SIZES,
    WindowFeature,
)
from app.shared.enums import CandleInterval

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
