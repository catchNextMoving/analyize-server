"""Screen tractable raw histories under the requested V2 wick or volume score."""

from bisect import insort
from dataclasses import dataclass
from datetime import timedelta
from itertools import groupby
from math import log1p
from operator import itemgetter

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from app.candle_features.encoding import (
    build_candle_window_feature,
    candle_body_and_wicks,
    normalize_price_levels,
)
from app.candle_features.models import WINDOW_STRIDES
from app.core.deadline import remaining_timeout_seconds
from app.market_data.intervals import interval_duration
from app.shared.enums import CandleInterval
from app.similarity_search.adapters.postgres_bounded_windows import history_ranges
from app.similarity_search.adapters.postgres_rows import (
    _iter_completed_candidate_candles,
    _row_to_candidate,
    _row_to_listing,
    _window_id,
)
from app.similarity_search.candidate_policy import (
    passes_candidate_filters,
    passes_window_volume_filters,
)
from app.similarity_search.diversity import chart_identity, overlaps_selected
from app.similarity_search.policy import is_supported_short_interval_market
from app.similarity_search.retrieval_policy import (
    MAX_NATIVE_WINDOWS,
    candle_metadata,
    price_distance,
)
from app.similarity_search.scoring_v2 import prepare_channel_rms
from app.similarity_search.turnover import cumulative_turnover, turnover_penalty

# Payload size and scalar comparisons are bounded independently. Large histories
# retain the existing indexed search.
MAX_CHANNEL_BARS = 524_288
MAX_CHANNEL_SAMPLES = 64_000_000
MAX_GROUP_BARS = 65_536
MAX_HALO_SAMPLES = 5_000_000
MAX_PROJECTED_BYTES = 256 * 1024 * 1024
MAX_PROJECTED_SERIES_BARS = 131_072
MAX_PROJECTED_VOLUME_SAMPLES = 4_000_000_000
MAX_PROJECTED_WICK_SAMPLES = 3_200_000_000
MAX_CHART_PRICE_SAMPLES = 160_000_000
MAX_WEIGHTED_SAMPLES = 48_000_000


@dataclass(frozen=True)
class ChannelScope:
    requests: list[dict]
    projected: bool


def _has_volume_filters(options):
    return any(
        threshold is not None
        for threshold in (
            options.min_avg_quote_volume,
            options.min_max_quote_volume,
            options.min_total_quote_volume,
            options.min_volume_spike_ratio,
        )
    )


def channel_scope(connection, targets, options):
    # Keep indexed proposals for a broad mixed-length search. Its unpublished
    # portion can be screened separately after the native index lookup.
    pattern = options.channel_pattern
    if pattern is not None and pattern.channel == "weighted" and any(size != len(pattern.columns[0]) for size, _ in targets): return None  # fmt: skip # noqa: E701
    return bounded_channel_scope(
        targets,
        options,
        lambda interval: history_ranges(connection, options, [interval.value]),
        MAX_CHART_PRICE_SAMPLES,
        stream_long_series=True,
    )


def projected_start_budget(count, stride):
    coarse = (count + stride - 1) // stride
    refinement = min(count - coarse, (count + 2 * stride - 1) // (2 * stride))
    return coarse + refinement


def bounded_channel_scope(
    targets,
    options,
    read_history,
    price_sample_limit,
    *,
    include_close_time=False,
    stream_long_series=False,
    feature_size=0,
    stride=1,
):
    if options.channel_pattern is None: return None  # fmt: skip # noqa: E701
    sizes_by_interval = {}
    for size, intervals in targets:
        for interval in intervals: sizes_by_interval.setdefault(interval, []).append(size)  # fmt: skip # noqa: E701
    dimensions = len(options.channel_pattern.columns)
    query_length = max(feature_size, len(options.channel_pattern.columns[0]))
    bars = samples = 0
    chart_price = options.channel_pattern.channel == "chart_price"
    weighted = options.channel_pattern.channel == "weighted"

    stream_long_series = (
        stream_long_series
        and options.channel_pattern.channel in {"wick", "volume_pattern"}
        and stride == 1
        and not include_close_time
    )
    projected = chart_price or weighted
    sample_limit = (
        MAX_PROJECTED_WICK_SAMPLES
        if options.channel_pattern.channel == "wick"
        else MAX_PROJECTED_VOLUME_SAMPLES
    )
    # An int64 timestamp and the exact columns the query reads, all eight bytes.
    bytes_per_bar = (
        16
        if options.channel_pattern.channel == "volume_pattern"
        else 40 + 8 * _has_volume_filters(options)
    )
    if chart_price: bytes_per_bar = 8 * (1 + dimensions + _has_volume_filters(options))  # fmt: skip # noqa: E701
    if weighted:
        dimensions = 1
        bytes_per_bar = 48
    if include_close_time: bytes_per_bar += 8  # fmt: skip # noqa: E701
    requests = []
    group_bars = {}
    for interval in sorted(sizes_by_interval, key=interval_duration):
        sizes = sizes_by_interval[interval]
        step = interval_duration(interval)
        for row in read_history(interval):
            if not is_supported_short_interval_market(interval=interval, exchange=row["exchange"], symbol=row["symbol"], market_type=row["market_type"]): continue  # fmt: skip # noqa: E701
            span = (row["last_open"] - row["first_open"]) // step + 1
            if span < min(sizes): continue  # fmt: skip # noqa: E701
            bars += span
            samples += dimensions * sum(
                max(size, query_length)
                * projected_start_budget(max(0, span - size + 1), stride)
                for size in sizes
            )
            if chart_price and samples > price_sample_limit: return None  # fmt: skip # noqa: E701
            if weighted and samples > MAX_WEIGHTED_SAMPLES: return None  # fmt: skip # noqa: E701
            key = chart_identity(_row_to_listing(row), interval)
            group_bars[key] = group_bars.get(key, 0) + span
            if (
                bars > MAX_CHANNEL_BARS
                or samples > MAX_CHANNEL_SAMPLES
                or group_bars[key] > MAX_GROUP_BARS
            ):
                if (
                    (span > MAX_PROJECTED_SERIES_BARS and not stream_long_series)
                    or bars * bytes_per_bar > MAX_PROJECTED_BYTES
                    or samples > sample_limit
                ):
                    return None
                projected = True
            requests.append(
                dict(
                    row,
                    interval_code=interval.value,
                    channel_group=key,
                    native_sizes=sizes,
                    projection_stride=stride,
                    bar_count=span,
                    window_start_time=row["first_open"],
                    window_end_time=row["last_open"] + timedelta(microseconds=1),
                )
            )
    # Small groups establish a competitive score before the largest reads.
    requests.sort(
        key=lambda row: (group_bars[row["channel_group"]], row["channel_group"])
    )
    if stream_long_series and any(
        r["bar_count"] > MAX_PROJECTED_SERIES_BARS for r in requests
    ):
        requests = [
            block for row in requests for block in _projected_history_blocks(row)
        ]
        if sum(r["bar_count"] for r in requests) * bytes_per_bar > MAX_PROJECTED_BYTES: return None  # fmt: skip # noqa: E701
    return ChannelScope(requests, projected)


def _projected_history_blocks(row):
    if row["bar_count"] <= MAX_PROJECTED_SERIES_BARS:
        yield row
        return
    step = interval_duration(row["interval_code"])
    first, last = row["first_open"], row["last_open"]
    max_size = max(row["native_sizes"])
    capacity = MAX_GROUP_BARS // 4
    while first <= last:
        end = min(last, first + (capacity - 1) * step)
        # Read the trailing bars needed by this block's last possible start.
        # The next block owns subsequent starts for every requested window size.
        stop = end + step if end == last else end - (max_size - 2) * step
        yield dict(
            row,
            first_open=first,
            last_open=end,
            bar_count=(end - first) // step + 1,
            projection_start_before=stop,
        )
        first = stop


def indexed_channel_radius(rows, pattern) -> int | None:
    """Spend the raw-bar and aligned-sample budgets across the fetched seeds."""
    if pattern is None or not rows: return None  # fmt: skip # noqa: E701
    sizes = [row["window_size"] for row in rows]
    query_size = len(pattern.columns[0])
    points_per_start = len(pattern.columns) * sum(
        max(size, query_size) for size in sizes
    )
    by_bars = (MAX_GROUP_BARS - sum(sizes)) // (2 * len(sizes))
    by_samples = (MAX_HALO_SAMPLES // points_per_start - 1) // 2
    radius = min(by_bars, by_samples)
    if radius < max(WINDOW_STRIDES[size] for size in sizes): return None  # fmt: skip # noqa: E701
    return radius


def _channel_columns(bars, pattern):
    if pattern.channel == "wick":
        upper, lower = [], []
        for bar in bars:
            _, hi, lo = candle_body_and_wicks(bar)
            upper.append(hi)
            lower.append(lo)
        return upper, lower
    return (
        [log1p(c.quote_volume) if c.quote_volume is not None else None for c in bars],
    )


def _window_scores(bars, columns, size, step, distances, turnover_cdf=None):
    turnover_windows = None
    if turnover_cdf is not None and len(bars) >= size:
        raw = np.asarray([bar.quote_volume for bar in bars], dtype=float)
        turnover_windows = sliding_window_view(raw, size)
    block_start = -256
    run_start = 0
    for end in range(1, len(bars) + 1):
        if end > 1 and bars[end-1].open_time - bars[end-2].open_time != step: run_start = end-1  # fmt: skip # noqa: E701
        start = end - size
        if start < run_start: continue  # fmt: skip # noqa: E701
        if end % 256 == 0: remaining_timeout_seconds(1.0)  # fmt: skip # noqa: E701
        if len(columns) == 2:
            upper, lower = columns
            error = (
                distances[0](upper[start:end]) + distances[1](lower[start:end])
            ) / 2
        else:
            values = columns[0][start:end]
            error = (
                1.0 if None in values else distances[0](normalize_price_levels(values))
            )
            if turnover_windows is not None and None not in values:
                if start >= block_start + 256:
                    block_start = start
                    profiles = cumulative_turnover(
                        turnover_windows[start : start + 256]
                    )
                    penalties = turnover_penalty(turnover_cdf, profiles)
                error += float(penalties[start - block_start])
        yield start, max(0.0, 1.0 - error)


def _history_batches(requests, *, compact=False):
    max_bars = MAX_GROUP_BARS if compact else MAX_GROUP_BARS // 4
    batch = []
    count = 0
    for row in requests:
        if batch and (count + row["bar_count"] > max_bars or len(batch) >= 64):
            yield batch
            batch = []
            count = 0
        batch.append(row)
        count += row["bar_count"]
    if batch: yield batch  # fmt: skip # noqa: E701


def channel_windows(connection, requests, options, query):
    def histories():
        for batch in _history_batches(requests):
            for row, bars in zip(
                batch, _iter_completed_candidate_candles(connection, batch), strict=True
            ):
                yield row["channel_group"], row, bars, row["native_sizes"]

    return _select_channel_windows(histories(), options, query)


def indexed_channel_windows(rows, halos, options, query):
    histories = (
        (
            chart_identity(_row_to_listing(row), CandleInterval(row["interval_code"])),
            row,
            bars,
            (row["window_size"],),
        )
        for row, bars in zip(rows, halos, strict=True)
    )
    return _select_channel_windows(sorted(histories, key=itemgetter(0)), options, query)


def _competitive_windows(histories_for_chart, options, distances, cutoff):
    proposals = {}
    filter_volume = _has_volume_filters(options)
    for _, row, bars, sizes in histories_for_chart:
        remaining_timeout_seconds(1.0)
        if options.start_time_from is not None: bars = [c for c in bars if c.open_time >= options.start_time_from]  # fmt: skip # noqa: E701
        if options.end_time_to is not None: bars = [c for c in bars if c.close_time <= options.end_time_to]  # fmt: skip # noqa: E701
        quotes = [bar.quote_volume for bar in bars] if filter_volume else None
        if quotes is not None:
            peak = max((q for q in quotes if q is not None), default=-1.0)
            if peak < max(options.min_avg_quote_volume or 0.0, options.min_max_quote_volume or 0.0): continue  # fmt: skip # noqa: E701
        step = interval_duration(row["interval_code"])
        columns = _channel_columns(bars, options.channel_pattern)
        for size in sizes:
            if size not in distances:
                distances[size] = tuple(
                    prepare_channel_rms(q, size)
                    for q in options.channel_pattern.columns
                )
            for start, score in _window_scores(
                bars,
                columns,
                size,
                step,
                distances[size],
                options.channel_pattern.turnover_cdf,
            ):
                score_key = (-round(score, 6), round(1.0 - score, 9))
                if cutoff is not None and score_key > cutoff[:2]: continue  # fmt: skip # noqa: E701
                if quotes is not None and not passes_window_volume_filters(quotes[start:start+size], options): continue  # fmt: skip # noqa: E701
                window_id = _window_id(
                    row["market_symbol_id"],
                    row["interval_code"],
                    bars[start].open_time,
                    size,
                )
                key = (*score_key, window_id)
                if cutoff is None or key < cutoff:
                    proposals[key] = (row, bars, start, size)
    return proposals


def _select_channel_windows(histories, options, query):
    """Groups have disjoint chart identities. A full top-k's worst score can only improve."""
    winners = []
    examined = 0
    distances = {}
    for _, histories_for_chart in groupby(histories, key=itemgetter(0)):
        cutoff = winners[-1][0] if len(winners) == options.top_k else None
        proposals = _competitive_windows(
            histories_for_chart, options, distances, cutoff
        )
        for key in sorted(proposals):
            if len(winners) == options.top_k and key >= winners[-1][0]: break  # fmt: skip # noqa: E701
            if examined == MAX_NATIVE_WINDOWS: return None  # fmt: skip # noqa: E701
            remaining_timeout_seconds(1.0)
            examined += 1
            row, bars, start, size = proposals[key]
            window = bars[start : start + size]
            feature = build_candle_window_feature(window, size)
            record = dict(
                row,
                window_size=size,
                window_start_time=window[0].open_time,
                window_end_time=window[-1].close_time,
                vector_distance=price_distance(query, feature),
                **candle_metadata(window),
            )
            candidate = _row_to_candidate(record, window, feature=feature)
            if not passes_candidate_filters(candidate, options) or overlaps_selected(candidate, (c for _, c in winners)): continue  # fmt: skip # noqa: E701
            insort(winners, (key, candidate), key=itemgetter(0))
            if len(winners) > options.top_k: winners.pop()  # fmt: skip # noqa: E701
    return [candidate for _, candidate in winners]
