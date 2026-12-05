"""Read every eligible native start in a finite, budgeted minute-chart search."""

from itertools import pairwise
from math import ceil

import numpy as np

from app.candle_features.encoding import (
    build_feature_point_window_feature,
    candle_feature_points,
)
from app.market_data.intervals import interval_duration
from app.shared.enums import CandleInterval
from app.similarity_search.adapters.postgres_bounded_windows import (
    _LISTING_COLUMNS,
    _catalog_filter,
)
from app.similarity_search.adapters.postgres_channel_windows import _has_volume_filters
from app.similarity_search.adapters.postgres_projected_windows import (
    _eligible_volume_windows,
)
from app.similarity_search.adapters.postgres_rows import (
    _iter_completed_candidate_candles,
    _row_to_candidate,
    _row_to_listing,
)
from app.similarity_search.adapters.projected_weighted_scores import (
    weighted_projection_scores,
)
from app.similarity_search.bounded_ranking import BoundedWindowPool, WindowSeries
from app.similarity_search.candidate_policy import passes_candidate_filters
from app.similarity_search.diversity import chart_identity
from app.similarity_search.policy import SUPPORTED_SHORT_INTERVALS
from app.similarity_search.retrieval_policy import candle_metadata, price_distance


def minute_bound_listings(connection, targets, options, feature):
    pattern = options.channel_pattern
    if options.start_time_from is None or options.end_time_to is None or pattern is None or pattern.weights is None: return None  # fmt: skip # noqa: E701
    if len(pattern.columns) != 4 or len(pattern.columns[0]) < 2: return None  # fmt: skip # noqa: E701
    if pattern.weights.volatility and pattern.log_close_pattern is None: return None  # fmt: skip # noqa: E701
    duration = options.end_time_to - options.start_time_from
    bars_by_interval = {}
    cells = 0
    for size, group in targets:
        for interval in group:
            if interval not in SUPPORTED_SHORT_INTERVALS: return None  # fmt: skip # noqa: E701
            bars = ceil(duration / interval_duration(interval))
            bars_by_interval[interval] = bars
            count = max(0, bars - size + 1)
            cells += count * max(size, feature.window_size, len(pattern.columns[0]))
    if not cells: return []  # fmt: skip # noqa: E701
    # Share one set of raw candles across lengths. Budget DB materialization
    # separately from the number of values compared in chunked projections.
    limit = min(32_768 // sum(bars_by_interval.values()), 8_000_000 // cells)
    if not limit: return None  # fmt: skip # noqa: E701
    where, params = _catalog_filter(options, minute_only=True)
    rows = connection.execute(
        f"select {_LISTING_COLUMNS} from market_symbol catalog where {where} order by id limit %s",
        (*params, limit + 1),
    ).fetchall()
    return rows if len(rows) <= limit else None


def _window_builder(request, bars, points, size, query, options):
    def materialize(start):
        window = bars[start : start + size]
        feature = build_feature_point_window_feature(points[start : start + size], size)
        row = dict(
            request,
            window_size=size,
            window_start_time=window[0].open_time,
            window_end_time=window[-1].close_time,
            vector_distance=price_distance(query, feature),
            **candle_metadata(window),
        )
        candidate = _row_to_candidate(row, window, feature=feature)
        return candidate if passes_candidate_filters(candidate, options) else None

    return materialize


def minute_window_pool(connection, listings, targets, options, feature, alignment):
    sizes_by_interval = {}
    for size, group in targets:
        for interval in group: sizes_by_interval.setdefault(interval, []).append(size)  # fmt: skip # noqa: E701
    requests = [
        dict(
            row,
            interval_code=iv.value,
            window_start_time=options.start_time_from,
            window_end_time=options.end_time_to,
        )
        for row in listings
        for iv in sizes_by_interval
    ]
    pool = BoundedWindowPool([])
    for request, bars in zip(
        requests, _iter_completed_candidate_candles(connection, requests), strict=True
    ):
        interval = CandleInterval(request["interval_code"])
        if len(bars) < min(sizes_by_interval[interval]): continue  # fmt: skip # noqa: E701
        identity = chart_identity(_row_to_listing(request), interval)
        step = interval_duration(interval)
        gaps = np.cumsum(
            [0, *(b.open_time - a.open_time != step for a, b in pairwise(bars))]
        )
        points = candle_feature_points(bars)
        prices = np.asarray(
            [
                [getattr(c, key) for c in bars]
                for key in ("open", "high", "low", "close")
            ],
            dtype=float,
        )
        quotes = np.asarray([b.quote_volume for b in bars], dtype=float)
        allowed_end = np.asarray([b.close_time <= options.end_time_to for b in bars])
        for size in sizes_by_interval[interval]:
            if size > len(bars): continue  # fmt: skip # noqa: E701
            valid = (gaps[size - 1 :] == gaps[: len(bars) - size + 1]) & allowed_end[
                size - 1 :
            ]
            if _has_volume_filters(options): valid &= _eligible_volume_windows(quotes, size, options)  # fmt: skip # noqa: E701
            bounds = weighted_projection_scores(
                prices,
                quotes,
                options.channel_pattern,
                feature,
                size,
                valid,
                alignment=alignment,
            )
            starts = np.flatnonzero(valid)
            # Keep uncertain bounds eligible and order starts in compact arrays.
            bounds[valid & ~np.isfinite(bounds)] = 1.0
            order = starts[np.argsort(-bounds[starts], kind="stable")]
            pool.series.append(
                WindowSeries(
                    identity,
                    bars,
                    size,
                    _window_builder(request, bars, points, size, feature, options),
                    order,
                    bounds,
                )
            )

    return pool
