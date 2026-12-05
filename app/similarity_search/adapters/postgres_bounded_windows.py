"""Exhaust every native start when the requested date and listing scope fits in memory."""

from datetime import timedelta
from math import ceil
from typing import Any

from app.candle_features.encoding import (
    build_feature_point_window_feature,
    candle_feature_points,
)
from app.candle_features.models import WindowFeature
from app.core.deadline import remaining_timeout_seconds
from app.market_data.intervals import interval_duration
from app.similarity_search.adapters.postgres_filters import _classification_filters
from app.similarity_search.adapters.postgres_rows import (
    _is_complete_candidate_window,
    _iter_completed_candidate_candles,
    _row_to_candidate,
)
from app.similarity_search.candidate_policy import passes_candidate_filters
from app.similarity_search.models import CandidateSegment, SearchOptions
from app.similarity_search.policy import (
    SUPPORTED_SHORT_INTERVAL_EXCHANGES,
    SUPPORTED_SHORT_INTERVAL_MARKET_TYPES,
    SUPPORTED_SHORT_INTERVAL_SYMBOLS,
    SUPPORTED_SHORT_INTERVALS,
    is_supported_short_interval_market,
)
from app.similarity_search.retrieval_policy import (
    MAX_NATIVE_SAMPLES,
    MAX_NATIVE_WINDOWS,
    RetrievalTargets,
    candle_metadata,
    price_distance,
)

# Minute-only periods span at most two underlying symbols. Neighboring windows
# share their candle objects and per-candle shape values, even across lengths.
_MAX_BOUNDED_MINUTE_SAMPLES = 400_000

_LISTING_COLUMNS = """catalog.id as market_symbol_id, exchange, market_type, symbol, listing_id,
                 display_name, asset_class, instrument_type, product_form, data_provider, currency"""


def bounded_listing_scope(
    connection: Any, targets: RetrievalTargets, options: SearchOptions
) -> list[dict[str, Any]] | None:
    """Return all matching listings or None when the exhaustive budget would be exceeded."""
    if options.start_time_from is None or options.end_time_to is None:
        if not options.include_symbols: return None  # fmt: skip # noqa: E701
        intervals = sorted(
            {interval.value for _, group in targets for interval in group}
        )
        return _named_listing_scope(connection, targets, options, intervals)
    duration = options.end_time_to - options.start_time_from
    counts = [
        (
            interval,
            size,
            max(0, ceil(duration / interval_duration(interval)) - size + 1),
        )
        for size, intervals in targets
        for interval in intervals
    ]
    long_counts = [
        item for item in counts if item[0] not in SUPPORTED_SHORT_INTERVALS and item[2]
    ]
    # Every listing can have long intervals. Only supported minute markets can
    # contribute the additional minute windows.
    common_counts = long_counts or counts
    windows = sum(count for _, _, count in common_counts)
    samples = sum(size * count for _, size, count in common_counts)
    if not windows: return []  # fmt: skip # noqa: E701
    sample_limit = MAX_NATIVE_SAMPLES if long_counts else _MAX_BOUNDED_MINUTE_SAMPLES
    limit = min(MAX_NATIVE_WINDOWS // windows, sample_limit // samples)
    if not limit and not options.include_symbols: return None  # fmt: skip # noqa: E701
    where, params = _catalog_filter(options, minute_only=not long_counts)
    viable_intervals = sorted(
        {interval.value for interval, _, count in counts if count}
    )

    def read_if_bounded(where, params) -> list[dict[str, Any]] | None:
        rows = connection.execute(
            f"""select {_LISTING_COLUMNS} from market_symbol catalog where {where} order by id limit %s""",
            (*params, limit + 1),
        ).fetchall()
        if len(rows) > limit: return None  # fmt: skip # noqa: E701
        if long_counts:
            total_windows, total_samples = len(rows) * windows, len(rows) * samples
            for interval, size, count in counts:
                if interval not in SUPPORTED_SHORT_INTERVALS or not count: continue  # fmt: skip # noqa: E701
                extra = count * sum(_supports_interval(row, interval) for row in rows)
                total_windows += extra
                total_samples += size * extra
            if total_windows > MAX_NATIVE_WINDOWS or total_samples > MAX_NATIVE_SAMPLES: return None  # fmt: skip # noqa: E701
        return rows

    if limit:
        rows = read_if_bounded(where, params)
        if rows is not None: return rows  # fmt: skip # noqa: E701

    if options.include_symbols:
        return _named_listing_scope(connection, targets, options, viable_intervals)
    # Today's catalog includes listings with no candles in older periods. One
    # indexed existence probe per listing gives a tighter conservative bound.
    history = """(select true from kline_candle candle
                          where candle.market_symbol_id = catalog.id
                            and candle.interval_code = any(%s)
                            and candle.open_time >= %s and candle.open_time < %s
                          limit 1)"""
    return read_if_bounded(
        f"{where} and {history}",
        [*params, viable_intervals, options.start_time_from, options.end_time_to],
    )


def _catalog_filter(options, *, minute_only):
    conditions, params = _classification_filters(options, table_alias="catalog")
    if minute_only:
        conditions.extend(
            (
                "upper(catalog.exchange) = any(%s)",
                "upper(catalog.symbol) = any(%s)",
                "upper(catalog.market_type) = any(%s)",
            )
        )
        params.extend(
            map(
                list,
                (
                    SUPPORTED_SHORT_INTERVAL_EXCHANGES,
                    SUPPORTED_SHORT_INTERVAL_SYMBOLS,
                    SUPPORTED_SHORT_INTERVAL_MARKET_TYPES,
                ),
            )
        )
    for column, values, exclude in (
        ("symbol", options.include_symbols, False),
        ("symbol", options.exclude_symbols, True),
        ("market_type", options.market_types, False),
    ):
        if values:
            conditions.append(
                f"{'not ' if exclude else ''}(upper(catalog.{column}) = any(%s))"
            )
            params.append(list(values))
    return " and ".join(conditions) or "true", params


def _named_listing_scope(connection, targets, options, intervals):
    sizes_by_code = {
        code: [size for size, group in targets if code in group] for code in intervals
    }
    return _bounded_history_ranges(
        connection, history_ranges(connection, options, intervals), sizes_by_code
    )


def history_ranges(connection, options, intervals):
    where, params = _catalog_filter(
        options,
        minute_only=all(code in SUPPORTED_SHORT_INTERVALS for code in intervals),
    )
    constraints = ["market_symbol_id = catalog.id", "interval_code = iv.code"]
    bounds = []
    for predicate, value in (
        ("open_time >= %s", options.start_time_from),
        ("open_time < %s", options.end_time_to),
    ):
        if value is not None:
            constraints.append(predicate)
            bounds.append(value)
    ordered_bar = f"select open_time from kline_candle where {' and '.join(constraints)} order by open_time"
    return connection.execute(
        f"""select {_LISTING_COLUMNS}, iv.code as history_interval,
                   first_bar.open_time as first_open, last_bar.open_time as last_open
            from market_symbol catalog cross join unnest(%s::text[]) iv(code)
            cross join lateral ({ordered_bar} asc limit 1) first_bar
            cross join lateral ({ordered_bar} desc limit 1) last_bar
            where {where} order by catalog.id, iv.code""",
        (intervals, *bounds, *bounds, *params),
    ).fetchall()


def _bounded_history_ranges(connection, rows, sizes_by_code):
    def cost(row):
        code = row["history_interval"]
        bars = (row["last_open"] - row["first_open"]) // interval_duration(code) + 1
        sizes = sizes_by_code[code]
        return (
            sum(max(0, bars - size + 1) for size in sizes),
            sum(size * max(0, bars - size + 1) for size in sizes),
        )

    ranges = []
    windows = samples = 0
    for row in rows:
        if not _supports_interval(row, row["history_interval"]): continue  # fmt: skip # noqa: E701
        starts, points = cost(row)
        if not starts: continue  # fmt: skip # noqa: E701
        ranges.append(row)
        windows += starts
        samples += points
    if windows <= MAX_NATIVE_WINDOWS and samples <= MAX_NATIVE_SAMPLES: return ranges  # fmt: skip # noqa: E701

    # Inspect only index keys. Limit their combined count even for fragmented
    # listings; one extra key detects overflow before any candle payload is read.
    sizes = [size for group in sizes_by_code.values() for size in group]
    key_budget = (
        min(MAX_NATIVE_WINDOWS, MAX_NATIVE_SAMPLES // min(sizes)) + max(sizes) - 1
    )
    result = []
    windows = samples = 0
    for row in ranges:
        code = row["history_interval"]
        keys = connection.execute(
            """select open_time from kline_candle where market_symbol_id = %s
               and interval_code = %s and open_time >= %s and open_time <= %s
               order by open_time limit %s""",
            (
                row["market_symbol_id"],
                code,
                row["first_open"],
                row["last_open"],
                key_budget + 1,
            ),
        ).fetchall()
        if len(keys) > key_budget: return None  # fmt: skip # noqa: E701
        key_budget -= len(keys)
        for first, last in _contiguous_bounds(keys, interval_duration(code)):
            span = dict(row, first_open=first, last_open=last)
            starts, points = cost(span)
            if not starts: continue  # fmt: skip # noqa: E701
            windows += starts
            samples += points
            if windows > MAX_NATIVE_WINDOWS or samples > MAX_NATIVE_SAMPLES: return None  # fmt: skip # noqa: E701
            result.append(span)
    return result


def _contiguous_bounds(keys, step):
    if not keys: return  # fmt: skip # noqa: E701
    first = previous = keys[0]["open_time"]
    for key in keys[1:]:
        current = key["open_time"]
        if current - previous != step:
            yield first, previous
            first = current
        previous = current
    yield first, previous


def _supports_interval(listing, interval):
    return is_supported_short_interval_market(
        interval=interval,
        exchange=listing["exchange"],
        symbol=listing["symbol"],
        market_type=listing["market_type"],
    )


def native_windows(
    connection: Any,
    listings: list[dict[str, Any]],
    targets: RetrievalTargets,
    options: SearchOptions,
    query: WindowFeature,
) -> list[CandidateSegment]:
    duration = (
        options.end_time_to - options.start_time_from
        if options.start_time_from is not None and options.end_time_to is not None
        else None
    )
    sizes_by_interval: dict[str, list[int]] = {}
    for size, intervals in targets:
        for interval in intervals:
            if duration is not None and (size - 1) * interval_duration(interval) >= duration: continue  # fmt: skip # noqa: E701
            sizes_by_interval.setdefault(interval.value, []).append(size)
    requests = [
        dict(
            **listing,
            interval_code=interval,
            window_start_time=listing.get("first_open", options.start_time_from),
            window_end_time=listing["last_open"] + timedelta(microseconds=1)
            if "last_open" in listing
            else options.end_time_to,
        )
        for listing in listings
        for interval in sizes_by_interval
        if listing.get("history_interval", interval) == interval
        and _supports_interval(listing, interval)
    ]
    bars_by_request = _iter_completed_candidate_candles(connection, requests)
    candidates = []
    for request, bars in zip(requests, bars_by_request, strict=True):
        points = candle_feature_points(bars)
        for size in sizes_by_interval[request["interval_code"]]:
            for start in range(len(bars) - size + 1):
                remaining_timeout_seconds(1.0)
                window = bars[start : start + size]
                row = dict(
                    request,
                    window_size=size,
                    window_start_time=window[0].open_time,
                    window_end_time=window[-1].close_time,
                    feature_version=query.feature_version,
                )
                if not _is_complete_candidate_window(row, window): continue  # fmt: skip # noqa: E701
                feature = build_feature_point_window_feature(
                    points[start : start + size], size
                )
                row.update(
                    candle_metadata(window),
                    vector_distance=price_distance(query, feature),
                )
                candidate = _row_to_candidate(row, window, feature=feature)
                if passes_candidate_filters(candidate, options): candidates.append(candidate)  # fmt: skip # noqa: E701
    return candidates
