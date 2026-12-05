"""Screen bounded histories on the requested channel and verify the raw finalists."""

from itertools import groupby
from math import log1p
from operator import itemgetter

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from app.candle_features.encoding import build_candle_window_feature, resample_series
from app.core.deadline import remaining_timeout_seconds
from app.market_data.intervals import interval_duration
from app.market_data.shape_identity import shape_symbol
from app.shared.external_io import RepositoryInvalidResponse
from app.similarity_search.adapters.postgres_channel_windows import (
    _channel_columns,
    _has_volume_filters,
    _history_batches,
    _window_scores,
    indexed_channel_windows,
    projected_start_budget,
)
from app.similarity_search.adapters.postgres_compact_history import (
    _EPOCH,
    _MICROSECOND,
    _PG_EPOCH_MICROS,
    read_compact_history,
    sampled_start_count,
)
from app.similarity_search.adapters.postgres_rows import (
    _is_complete_candidate_window,
    _iter_completed_candidate_candles,
    _row_to_candidate,
)
from app.similarity_search.adapters.projected_weighted_scores import (
    weighted_projection_scores,
)
from app.similarity_search.adapters.sliding_distances import aligned_rms_by_start
from app.similarity_search.candidate_policy import passes_candidate_filters
from app.similarity_search.retrieval_policy import candle_metadata, price_distance
from app.similarity_search.scoring_v2 import prepare_channel_rms
from app.similarity_search.turnover import cumulative_turnover, turnover_penalty

_INDEX_FALLBACK_SECONDS = 15


def _read_projections(
    connection,
    batch,
    volume,
    end_time_to,
    *,
    filter_volume=False,
    price_channels=0,
    weighted=False,
    include_close_time=False,
):
    # Bytea carries fixed-width network-order integers/doubles without parsing
    # decimal prices or constructing a timestamp and Candle for every raw bar.
    fields = (
        ("quote_asset_volume",)
        if volume
        else ("open_price", "high_price", "low_price", "close_price")
    )
    if price_channels == 1: fields = ("close_price",)  # fmt: skip # noqa: E701
    if (filter_volume or weighted) and not volume: fields += ("quote_asset_volume",)  # fmt: skip # noqa: E701
    timestamps = ("open_time", "close_time") if include_close_time else ("open_time",)
    for records in _read_records(connection, batch, timestamps, fields, end_time_to):
        stamps = records["open_time"] + _PG_EPOCH_MICROS
        closes = (
            records["close_time"] + _PG_EPOCH_MICROS if include_close_time else None
        )
        columns, quotes = _projected_columns(
            records, fields, volume, filter_volume, price_channels, weighted
        )
        yield stamps, columns, quotes, closes


def _read_records(connection, batch, timestamps, fields, end_time_to, *, binary=False):
    # PostgreSQL sends timestamptz as signed microseconds since 2000. Convert
    # the complete column to Unix time once, preserving exact close boundaries.
    components = [f"pg_catalog.timestamptz_send({column})" for column in timestamps]
    components.extend(
        f"float8send(coalesce({field}::float8,0))"
        if field == "volume"
        else f"float8send(coalesce({field}::float8, 'NaN'::float8))"
        for field in fields
    )
    closed = "and close_time <= %s" if end_time_to is not None else ""
    sql = f"""
        select history.payload from unnest(%s::bigint[], %s::text[], %s::timestamptz[], %s::timestamptz[])
        with ordinality as request(market_id, interval_code, first_open, last_open, ord)
        cross join lateral (
            select string_agg({" || ".join(components)}, ''::bytea order by open_time) as payload
            from kline_candle c where c.market_symbol_id = request.market_id and c.interval_code = request.interval_code
              and open_time >= request.first_open and open_time <= request.last_open
              and close_time > open_time and close_time < current_timestamp {closed}
        ) history order by request.ord"""
    params = [
        [row[key] for row in batch]
        for key in ("market_symbol_id", "interval_code", "first_open", "last_open")
    ]
    if end_time_to is not None: params.append(end_time_to)  # fmt: skip # noqa: E701
    dtype = np.dtype(
        [*((name, ">i8") for name in timestamps), *((name, ">f8") for name in fields)]
    )
    cursor = (
        connection.execute(sql, tuple(params), binary=True)
        if binary
        else connection.execute(sql, tuple(params))
    )
    for result in cursor.fetchall(): yield np.frombuffer(result["payload"] or b"", dtype=dtype)  # fmt: skip # noqa: E701


def _projected_columns(
    records, fields, volume, filter_volume, price_channels, weighted
):
    quotes = (
        records["quote_asset_volume"] if volume or filter_volume or weighted else None
    )
    if quotes is not None and np.any((quotes < 0) | np.isinf(quotes)): raise RepositoryInvalidResponse("invalid projected quote volume")  # fmt: skip # noqa: E701
    if volume:
        # Use the same scalar log as final scoring even for nearly flat volume.
        columns = (np.fromiter(map(log1p, quotes), float, count=len(quotes)),)
    elif price_channels == 1:
        close = records["close_price"]
        if np.any(close <= 0) or not np.isfinite(close).all(): raise RepositoryInvalidResponse("invalid projected close price")  # fmt: skip # noqa: E701
        columns = (np.log(close),)
    else:
        opening, high, low, closing = (records[field] for field in fields[:4])
        body_high = np.maximum(opening, closing)
        body_low = np.minimum(opening, closing)
        invalid = (low <= 0) | (high < body_high) | (low > body_low)
        if invalid.any() or not all(
            np.isfinite(records[field]).all() for field in fields[:4]
        ):
            raise RepositoryInvalidResponse("invalid projected candle prices")
        if weighted: columns = (opening, high, low, closing)  # fmt: skip # noqa: E701
        elif price_channels == 4: columns = tuple(np.log(records[field]) for field in fields[:4])  # fmt: skip # noqa: E701
        else:
            span = high - low
            columns = tuple(
                np.divide(v, span, out=np.zeros_like(span), where=span > 0)
                for v in (high - body_high, body_low - low)
            )
    return columns, quotes


def _could_meet_minimum(values, threshold):
    return (values >= threshold) | np.isclose(
        values, threshold, rtol=1e-12, atol=1e-300
    )


def _eligible_volume_windows(quotes, size, options):
    windows = sliding_window_view(quotes, size)
    peak = windows.max(axis=1)
    valid = np.isfinite(peak)
    if options.min_max_quote_volume is not None: valid &= peak >= options.min_max_quote_volume  # fmt: skip # noqa: E701
    if all(v is None for v in (options.min_avg_quote_volume, options.min_total_quote_volume, options.min_volume_spike_ratio)): return valid  # fmt: skip # noqa: E701
    # Keep boundary cases for the authoritative scalar comparison after reading
    # the full candle window. At most 144 nonnegative doubles are summed.
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        total = windows.sum(axis=1)
        avg = total / size
        if options.min_total_quote_volume is not None:
            valid &= _could_meet_minimum(total, options.min_total_quote_volume)
        if options.min_avg_quote_volume is not None:
            valid &= _could_meet_minimum(avg, options.min_avg_quote_volume)
        if options.min_volume_spike_ratio is not None:
            spike = np.divide(peak, avg, out=np.zeros_like(peak), where=avg > 0)
            uncertain = ((peak > 0) & (avg < np.finfo(float).tiny)) | np.isinf(avg)
            valid &= (
                _could_meet_minimum(spike, options.min_volume_spike_ratio) | uncertain
            )
    return valid


def _chart_price_scores(columns, queries, size, valid):
    windows = [sliding_window_view(col, size) for col in columns]
    length = len(queries[0])
    positions = np.arange(length) * ((size - 1) / (length - 1))
    left = positions.astype(int)
    right = np.minimum(left + 1, size - 1)
    fraction = positions - left
    scores = np.full(len(valid), -np.inf)
    block_size = max(1, min(512, 65_536 // length))
    for start in range(0, len(valid), block_size):
        remaining_timeout_seconds(1.0)
        indices = np.flatnonzero(valid[start : start + block_size]) + start
        if not len(indices): continue  # fmt: skip # noqa: E701
        low = windows[2][indices].min(axis=1, keepdims=True)
        span = windows[1][indices].max(axis=1, keepdims=True) - low
        squared = np.zeros(len(indices))
        for window, query in zip(windows, queries, strict=True):
            x = window[indices]
            x = np.divide(x - low, span, out=np.full(x.shape, 0.5), where=span != 0)
            if size != length: x = x[:, left] * (1 - fraction) + x[:, right] * fraction  # fmt: skip # noqa: E701
            squared += np.mean((x - query) ** 2, axis=1)
        scores[indices] = 1.0 - np.sqrt(squared / 4)
    return scores


def _volume_contenders(series, expected, size, valid, floor):
    """Discard only windows whose normalized RMS cannot reach the retained score."""
    # Interpolation is linear and preserves constant offsets. Expand the squared
    # error before dividing by the window's price-independent volume range.
    length = len(expected)
    positions = np.arange(length) * ((size - 1) / (length - 1))
    left = positions.astype(int)
    right = np.minimum(left + 1, size - 1)
    fraction = positions - left

    def weights(a, b):
        return (
            np.bincount(left, weights=a, minlength=size)
            + np.bincount(right, weights=b, minlength=size)
        ) / length

    values = np.nan_to_num(series, nan=0.0)
    averages = np.correlate(values, weights(1 - fraction, fraction), mode="valid")
    products = np.correlate(
        values, weights((1 - fraction) * expected, fraction * expected), mode="valid"
    )
    squares = np.correlate(
        values * values, weights((1 - fraction) ** 2, fraction**2), mode="valid"
    )
    if size != length:
        adjacent = (
            np.bincount(left, weights=2 * fraction * (1 - fraction), minlength=size)[
                :-1
            ]
            / length
        )
        squares += np.correlate(values[:-1] * values[1:], adjacent, mode="valid")
    windows = sliding_window_view(series, size)
    low, high = windows.min(axis=1), windows.max(axis=1)
    span = high - low
    squared = (
        squares
        - 2 * low * averages
        + low * low
        - 2 * span * (products - low * expected.mean())
        + span * span * np.mean(expected**2)
    )
    # Each dot product sums at most 144 nonnegative log-volume samples. Keep a
    # conservative absolute roundoff allowance in the original squared units,
    # including when a small span makes the expanded expression ill-conditioned.
    scale = np.maximum(np.abs(low), np.abs(high)) + span
    allowance = 4096 * np.finfo(float).eps * scale**2 + np.finfo(float).tiny
    return valid & (
        (span == 0) | (squared <= ((1 - floor + 1e-7) * span) ** 2 + allowance)
    )


def _projected_scores(columns, pattern, size, valid, floor=None, *, quotes=None):
    length = max(size, len(pattern.columns[0]))
    queries = [np.asarray(resample_series(list(q), length)) for q in pattern.columns]
    if pattern.channel == "chart_price" and len(queries) == 4: return _chart_price_scores(columns, queries, size, valid)  # fmt: skip # noqa: E701
    if pattern.channel == "wick":
        remaining_timeout_seconds(1.0)
        upper, lower = (
            aligned_rms_by_start(col, query, size)
            for col, query in zip(columns, queries, strict=True)
        )
        return np.where(valid, np.maximum(0.0, 1.0 - (upper + lower) / 2), -np.inf)
    if pattern.channel == "volume_pattern" and floor is not None and floor > 0:
        valid = _volume_contenders(columns[0], queries[0], size, valid, floor)
    windows = sliding_window_view(columns[0], size)
    turnovers = (
        sliding_window_view(quotes, size) if pattern.turnover_cdf is not None else None
    )
    positions = np.arange(length) * ((size - 1) / (length - 1))
    left = positions.astype(int)
    right = np.minimum(left + 1, size - 1)
    fraction = positions - left
    scores = np.full(len(valid), -np.inf)
    indices = np.flatnonzero(valid)
    block_size = max(1, min(512, 65_536 // length))
    for start in range(0, len(indices), block_size):
        remaining_timeout_seconds(1.0)
        block = indices[start : start + block_size]
        x = windows[block]
        lo = x.min(axis=1, keepdims=True)
        span = x.max(axis=1, keepdims=True) - lo
        x = np.divide(x - lo, span, out=np.full(x.shape, 0.5), where=span != 0)
        if size != length: x = x[:, left] * (1 - fraction) + x[:, right] * fraction  # fmt: skip # noqa: E701
        error = np.sqrt(np.mean((x - queries[0]) ** 2, axis=1))
        if turnovers is not None:
            error += turnover_penalty(
                pattern.turnover_cdf, cumulative_turnover(turnovers[block])
            )
        scores[block] = np.maximum(0.0, 1.0 - np.nan_to_num(error, nan=1.0))
    return scores


def _source_overlap_bounds(row, exclusion):
    if exclusion is None or row["interval_code"] != exclusion.interval.value: return None  # fmt: skip # noqa: E701
    exchange = row.get("exchange") or ""
    if exchange.upper() != exclusion.exchange or shape_symbol(row["symbol"], exchange) != shape_symbol(exclusion.symbol, exclusion.exchange): return None  # fmt: skip # noqa: E701
    return (exclusion.start_time - _EPOCH) // _MICROSECOND, (
        exclusion.end_time - _EPOCH
    ) // _MICROSECOND


def _price_screen(
    columns, quotes, pattern, query_feature, size, valid, stride, floor, start_cap=None
):
    def score(mask):
        if pattern.channel == "weighted": return weighted_projection_scores(columns, quotes, pattern, query_feature, size, mask)  # fmt: skip # noqa: E701
        return _projected_scores(columns, pattern, size, mask, floor, quotes=quotes)

    if start_cap is not None:
        if not start_cap: return np.full(len(valid), -np.inf)  # fmt: skip # noqa: E701
        count = np.count_nonzero(valid)
        stride = (count + start_cap - 1) // start_cap
    if stride <= 1: return score(valid)  # fmt: skip # noqa: E701
    # Sampling indexes eligible starts, so holes and liquidity filters cannot
    # move every qualifying window off the grid. Refine beside strong anchors.
    eligible = np.flatnonzero(valid)
    anchors = eligible[::stride]
    mask = np.zeros_like(valid)
    mask[anchors] = True
    scores = score(mask)
    budget = (
        projected_start_budget(len(eligible), stride)
        if start_cap is None
        else start_cap
    )
    allowance = budget - len(anchors)
    if not allowance: return scores  # fmt: skip # noqa: E701
    positions = np.flatnonzero(~mask[eligible])
    left = positions // stride
    right = np.minimum(left + 1, len(anchors) - 1)
    priority = np.maximum(scores[anchors[left]], scores[anchors[right]])
    order = np.lexsort((positions, -priority))
    mask[:] = False
    mask[eligible[positions[order[:allowance]]]] = True
    return np.maximum(scores, score(mask))


def _projection_batches(connection, requests, options):
    pattern = options.channel_pattern
    volume = pattern.channel == "volume_pattern"
    weighted = pattern.channel == "weighted"
    filter_volume = _has_volume_filters(options)
    price_channels = len(pattern.columns) if pattern.channel == "chart_price" else 0

    def regular(rows):
        readings = _read_projections(
            connection,
            rows,
            volume,
            options.end_time_to,
            filter_volume=filter_volume,
            weighted=weighted,
            price_channels=price_channels,
            include_close_time="index_cutoffs" in rows[0],
        )
        for row, reading in zip(rows, readings, strict=True): yield row, reading, None  # fmt: skip # noqa: E701

    for compact_interval, group in groupby(
        requests, lambda row: row["interval_code"] if "sampled_blocks" in row else None
    ):
        for rows in _history_batches(group, compact=compact_interval is not None):
            if compact_interval is None:
                yield from regular(rows)
                continue
            fields = ("open_price", "high_price", "low_price", "close_price")
            if volume or weighted or filter_volume: fields += ("quote_asset_volume",)  # fmt: skip # noqa: E701
            readings = read_compact_history(
                connection, rows, fields, options.end_time_to
            )
            for row, reading in zip(rows, readings, strict=True):
                if reading is None:
                    yield from regular(row["sampled_blocks"])
                    continue
                stamps, records, unpublished = reading
                columns, quotes = _projected_columns(
                    records, fields, volume, filter_volume, price_channels, weighted
                )
                yield row, (stamps, columns, quotes, None), unpublished


def _projected_finalists(
    connection,
    requests,
    options,
    limit,
    query_feature=None,
    *,
    reserve_index_time=False,
):
    pattern = options.channel_pattern
    # Keeping one additional raw score bounds every candidate not materialized.
    leaders = []
    # The maximum possible omitted score prevents a partial scan from certifying a result.
    if reserve_index_time and remaining_timeout_seconds(_INDEX_FALLBACK_SECONDS) < _INDEX_FALLBACK_SECONDS: return [], [], 1.0  # fmt: skip # noqa: E701
    filter_volume = _has_volume_filters(options)
    for row, (stamps, columns, quotes, closes), unpublished in _projection_batches(
        connection, requests, options
    ):
        step = interval_duration(row["interval_code"])
        gaps = np.r_[0, np.cumsum(np.diff(stamps) != step // _MICROSECOND)]
        exclusion = _source_overlap_bounds(row, options.query_window_exclusion)
        for size in row["native_sizes"]:
            if len(stamps) < size: continue  # fmt: skip # noqa: E701
            valid = gaps[size - 1 :] == gaps[: len(stamps) - size + 1]
            if "projection_start_before" in row:
                stop = (row["projection_start_before"] - _EPOCH) // _MICROSECOND
                valid &= stamps[: len(valid)] < stop
            if exclusion is not None:
                # A candle closes strictly after it opens. For a last bar
                # starting before the input, defer to its actual close time.
                valid &= (stamps[: len(valid)] >= exclusion[1]) | (
                    stamps[size - 1 :] < exclusion[0]
                )
            if closes is not None: valid &= closes[size-1:] > row["index_cutoffs"][size]  # fmt: skip # noqa: E701
            if unpublished is not None: valid &= unpublished[size-1:]  # fmt: skip # noqa: E701
            if filter_volume: valid &= _eligible_volume_windows(quotes,size,options)  # fmt: skip # noqa: E701
            if not valid.any(): continue  # fmt: skip # noqa: E701
            floor = leaders[limit][0] if len(leaders) > limit else None
            scores = _price_screen(
                columns,
                quotes,
                pattern,
                query_feature,
                size,
                valid,
                row.get("projection_stride", 1),
                floor,
                sampled_start_count(row, stamps, valid, size)
                if unpublished is not None
                else None,
            )
            keep = min(limit + 1, len(scores))
            indices = np.argpartition(scores, len(scores) - keep)[-keep:]
            leaders.extend(
                (float(scores[i]), row, size, int(stamps[i]))
                for i in indices
                if np.isfinite(scores[i])
            )
            leaders.sort(key=itemgetter(0), reverse=True)
            del leaders[limit + 1 :]
        if reserve_index_time and remaining_timeout_seconds(_INDEX_FALLBACK_SECONDS) < _INDEX_FALLBACK_SECONDS: return [], [], 1.0  # fmt: skip # noqa: E701
    omitted = leaders[limit][0] if len(leaders) > limit else None
    rows = []
    for _, row, size, micros in leaders[:limit]:
        step = interval_duration(row["interval_code"])
        start = _EPOCH + micros * _MICROSECOND
        rows.append(
            dict(
                row,
                window_start_time=start,
                window_end_time=start + step * size,
                window_size=size,
            )
        )
    verified_rows, windows = [], []
    for row, bars in zip(
        rows, _iter_completed_candidate_candles(connection, rows), strict=True
    ):
        if not _is_complete_candidate_window(row, bars): continue  # fmt: skip # noqa: E701
        verified_rows.append(row)
        windows.append(bars)
    return verified_rows, windows, omitted


def indexed_price_ranges(rows, radius, options):
    if radius is None: return []  # fmt: skip # noqa: E701
    requests = []
    for row in rows:
        step = interval_duration(row["interval_code"])
        size = row["window_size"]
        first = row["window_start_time"] - radius * step
        last = row["window_start_time"] + (size - 1 + radius) * step
        if options.start_time_from is not None: first = max(first, options.start_time_from)  # fmt: skip # noqa: E701
        if options.end_time_to is not None: last = min(last, options.end_time_to)  # fmt: skip # noqa: E701
        if last - first >= (size - 1) * step: requests.append(dict(row, first_open=first, last_open=last, native_sizes=(size,)))  # fmt: skip # noqa: E701
    return merge_indexed_price_ranges(requests)


def merge_indexed_price_ranges(requests):
    """Read intersecting seed ranges only once per listing, interval and length."""
    identity = itemgetter("market_symbol_id", "interval_code", "window_size")
    merged = []
    for (_, interval, _), group in groupby(
        sorted(requests, key=lambda r: (*identity(r), r["first_open"])), key=identity
    ):
        step = interval_duration(interval)
        current = None
        for row in group:
            if current is None or row["first_open"] > current["last_open"] + step:
                current = dict(row)
                merged.append(current)
            else:
                current["last_open"] = max(current["last_open"], row["last_open"])
            current["bar_count"] = (
                current["last_open"] - current["first_open"]
            ) // step + 1
    return merged


def projected_price_candidates(connection, requests, options, query):
    # This lane supplements the indexed pool. OHLC distance is one component
    # of the full price score, so its cutoff cannot prove the final mixed rank.
    rows, windows, _ = _projected_finalists(connection, requests, options, 512, query)
    return verified_price_candidates(zip(rows, windows, strict=True), options, query)


def verified_price_candidates(pairs, options, query):
    candidates = []
    for row, bars in pairs:
        remaining_timeout_seconds(1.0)
        size = row["window_size"]
        feature = build_candle_window_feature(bars, size)
        record = dict(
            row,
            window_start_time=bars[0].open_time,
            window_end_time=bars[-1].close_time,
            vector_distance=price_distance(query, feature),
            **candle_metadata(bars),
        )
        candidate = _row_to_candidate(record, bars, feature=feature)
        if passes_candidate_filters(candidate,options): candidates.append(candidate)  # fmt: skip # noqa: E701
    return candidates


def projected_channel_windows(connection, requests, options, query):
    pattern = options.channel_pattern
    verified_rows, windows, omitted = _projected_finalists(
        connection,
        requests,
        options,
        max(128, 8 * options.top_k),
        reserve_index_time=any("projection_start_before" in row for row in requests),
    )
    selected = indexed_channel_windows(verified_rows, windows, options, query)
    if selected is None or omitted is None: return selected  # fmt: skip # noqa: E701
    if len(selected) < options.top_k: return None  # fmt: skip # noqa: E701
    last = selected[-1]
    measures = tuple(prepare_channel_rms(q, last.window_size) for q in pattern.columns)
    _, score = next(
        _window_scores(
            last.candles,
            _channel_columns(last.candles, pattern),
            last.window_size,
            interval_duration(last.interval),
            measures,
            pattern.turnover_cdf,
        )
    )
    # Full scoring sorts by a six-decimal score, then distance and identity.
    # A one-unit margin avoids certifying truncated ties or float roundoff.
    return selected if score > omitted + 1e-6 else None
