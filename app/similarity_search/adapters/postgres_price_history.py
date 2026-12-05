"""Certify native V2 results from bounded blocks of a repeatable-read history."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from math import ceil, inf

import numpy as np
from psycopg.errors import QueryCanceled

from app.core.deadline import (
    SearchDeadlineExceeded,
    current_request_id,
    remaining_timeout_seconds,
    search_operation_deadline,
)
from app.core.monitoring import current_monitoring, measure_stage
from app.market_data.intervals import interval_duration
from app.similarity_search.adapters.mixed_history_bounds import (
    MixedHistoryBlock,
    MixedHistoryBounds,
)
from app.similarity_search.adapters.postgres_bounded_windows import (
    _supports_interval,
    history_ranges,
)
from app.similarity_search.adapters.postgres_channel_windows import (
    MAX_WEIGHTED_SAMPLES,
    _has_volume_filters,
)
from app.similarity_search.adapters.postgres_compact_history import _PG_EPOCH_MICROS
from app.similarity_search.adapters.postgres_history_blocks import (
    PRICE_FIELDS,
    HistoryBlocks,
)
from app.similarity_search.adapters.postgres_index_windows import read_distinct_windows
from app.similarity_search.adapters.postgres_projected_windows import (
    _eligible_volume_windows,
    _source_overlap_bounds,
    verified_price_candidates,
)
from app.similarity_search.adapters.price_history_bounds import (
    PriceHistoryBounds,
    log_price_columns,
)
from app.similarity_search.adapters.projected_weighted_scores import (
    weighted_projection_scores,
)
from app.similarity_search.diversity import (
    chart_identity,
    diverse_prefix,
    select_diverse_results,
)
from app.similarity_search.models import PartialHistoryCandidates
from app.similarity_search.policy import SUPPORTED_SHORT_INTERVALS
from app.similarity_search.retrieval_policy import retrieval_targets

_EPOCH = datetime(2000, 1, 1, tzinfo=UTC)
_MICROSECOND = timedelta(microseconds=1)
_BLOCK = 16_384
_MAX_BYTES = 128 * 1024**2
_MAX_MIXED_BYTES = 384 * 1024**2
_MAX_STARTS = 8192
_MARGIN = 1.01e-6

_LEADER = np.dtype([("upper", "f8"), ("start", "i8"), ("series", "i4"), ("size", "i4")])


def supports_history_search(options):
    pattern = options.channel_pattern
    if not pattern or not pattern.weights: return False  # fmt: skip # noqa: E701
    if pattern.measured_image or len(pattern.columns) == 1:
        dated = options.start_time_from is not None and options.end_time_to is not None
        return (
            (
                len(options.candidate_intervals) == 1
                or (
                    pattern.measured_image
                    and dated
                    and len(options.candidate_intervals) > 1
                )
            )
            and (pattern.measured_image or dated)
            and bool(
                pattern.weights.price_shape
                or pattern.weights.candle_shape
                or pattern.weights.wick
            )
        )
    if options.start_time_from is not None and (options.end_time_to is None or not options.candidate_intervals): return False  # fmt: skip # noqa: E701
    return len(pattern.columns) == 4 and (
        not pattern.weights.volatility or pattern.log_close_pattern is not None
    )


class HistoryLeaders:
    """Keep the strongest unresolved upper bounds and bound every discarded start."""

    def __init__(self, minimum_score=0.0):
        self.minimum_score = minimum_score
        self.rows = np.empty(0, dtype=_LEADER)
        self.omitted = -inf

    def add(self, upper, starts, series, size, valid):
        keep = np.flatnonzero(
            valid & (upper >= max(self.omitted, self.minimum_score - _MARGIN))
        )
        if not len(keep): return  # fmt: skip # noqa: E701
        entries = np.empty(len(keep), dtype=_LEADER)
        entries["upper"], entries["start"] = upper[keep], starts[keep]
        entries["series"], entries["size"] = series, size
        self.rows = np.concatenate((self.rows, entries))
        if len(self.rows) > _MAX_STARTS:
            leaders = np.argpartition(self.rows["upper"], -_MAX_STARTS)[-_MAX_STARTS:]
            self.rows = self.rows[leaders]
            self.omitted = float(self.rows["upper"].min())


def _screen_block(data, series, row, hi, feature, options, screens, alignment, leaders):
    starts, ends = data["start"], data["end"]
    step = interval_duration(row["interval_code"]) // _MICROSECOND
    gaps = np.cumsum(np.r_[False, np.diff(starts) != step])
    prices = np.asarray([data[key] for key in PRICE_FIELDS])
    if not np.isfinite(prices).all() or (prices <= 0).any(): return False  # fmt: skip # noqa: E701
    opening, high, low, closing = prices
    if np.any(high < np.maximum(opening, closing)) or np.any(
        low > np.minimum(opening, closing)
    ):
        return False
    pattern = options.channel_pattern
    weights = pattern.weights
    share = weights.price_shape / (
        weights.price_shape
        + weights.candle_shape
        + weights.wick
        + weights.volume_pattern
        + weights.volatility
    )
    # Weak price weights rarely eliminate a full native comparison.
    cutoff = max(leaders.omitted, leaders.minimum_score - _MARGIN)
    use_bins = (
        len(pattern.columns) == 4
        and not pattern.measured_image
        and share >= 0.5
        and cutoff > 0
    )
    mixed = isinstance(next(iter(screens.values())), MixedHistoryBounds)
    logs = log_price_columns(prices) if use_bins and not mixed else None
    quotes = (
        data["quote_asset_volume"] if "quote_asset_volume" in data.dtype.names else None
    )
    if quotes is not None and (np.any(quotes < 0) or np.isinf(quotes).any()): return False  # fmt: skip # noqa: E701
    exclusion = _source_overlap_bounds(row, options.query_window_exclusion)
    block = MixedHistoryBlock(prices, quotes) if mixed else None
    for size, screen in screens.items():
        length = len(data) - size + 1
        if length <= 0: continue  # fmt: skip # noqa: E701
        valid = (gaps[size - 1 :] == gaps[:length]) & (starts[:length] < hi)
        if options.end_time_to:
            valid &= ends[size - 1 :] <= (options.end_time_to - _EPOCH) // _MICROSECOND
        if exclusion:
            valid &= (starts[:length] >= exclusion[1] - _PG_EPOCH_MICROS) | (
                ends[size - 1 :] <= exclusion[0] - _PG_EPOCH_MICROS
            )
        if _has_volume_filters(options): valid &= _eligible_volume_windows(quotes, size, options)  # fmt: skip # noqa: E701
        if not valid.any(): continue  # fmt: skip # noqa: E701
        if mixed:
            upper = screen.upper_scores(block, valid_starts=valid, cutoff=cutoff)
            upper[~np.isfinite(upper)] = 1.0
            # For a dated DB query, use the elastic-alignment envelope on starts
            # whose sliding-moment bound could still beat the global cutoff.
            if (
                options.start_time_from is not None
                and alignment is not None
                and weights.price_shape
            ):
                possible = valid & (upper >= cutoff)
                if possible.any():
                    fine = weighted_projection_scores(
                        prices,
                        quotes,
                        pattern,
                        feature,
                        size,
                        possible,
                        alignment=alignment,
                    )
                    known = possible & np.isfinite(fine)
                    upper[known] = np.minimum(upper[known], fine[known])
            leaders.add(upper, starts, series, size, valid)
            continue
        if logs is not None:
            coarse = 1 - share * (1 - screen.upper_scores(logs))
            valid &= ~np.isfinite(coarse) | (coarse + _MARGIN >= cutoff)
        if not valid.any(): continue  # fmt: skip # noqa: E701
        upper = weighted_projection_scores(
            prices, quotes, pattern, feature, size, valid, alignment=alignment
        )
        upper[valid & ~np.isfinite(upper)] = 1.0
        leaders.add(upper, starts, series, size, valid)
    return True


def _request(row, start, size):
    # Stop immediately after the last required opening. An off-grid candle
    # following that opening must not invalidate an otherwise continuous window.
    until = start + (size - 1) * interval_duration(row["interval_code"]) + _MICROSECOND
    return dict(row, window_size=size, window_start_time=start, window_end_time=until)


@dataclass(frozen=True)
class ScoredStart:
    key: tuple
    window: tuple
    request: dict


def _leader_requests(entries, ranges):
    requests = []
    for entry in entries:
        row = ranges[entry["series"]]
        start = (_EPOCH + int(entry["start"]) * _MICROSECOND).astimezone(
            row["first_open"].tzinfo
        )
        requests.append(_request(row, start, int(entry["size"])))
    return requests


def _partial_history(db, blocks, leaders, ranges, feature, options):
    if not blocks.prefer_dense or not len(leaders.rows) or remaining_timeout_seconds(3) < 3: return None  # fmt: skip # noqa: E701
    order = np.argsort(-leaders.rows["upper"], kind="stable")[:128]
    requests = _leader_requests(leaders.rows[order], ranges)
    try:
        # A canceled optional read rolls back to the savepoint. The ordinary
        # search retains the rest of the request deadline.
        with (
            db.raw_connection.transaction(),
            search_operation_deadline(2, request_id=current_request_id()),
        ):
            candidates = verified_price_candidates(
                read_distinct_windows(db, requests), options, feature
            )
    except (SearchDeadlineExceeded, QueryCanceled): return None  # fmt: skip # noqa: E701
    return PartialHistoryCandidates(candidates)


def _rank_leaders(db, leaders, ranges, feature, options, score, reserve_seconds):
    ordered = leaders.rows[np.argsort(-leaders.rows["upper"], kind="stable")]
    ranked = []
    selected = []
    batch = 64
    index = 0
    while index < len(ordered):
        if remaining_timeout_seconds(reserve_seconds) < reserve_seconds: return None  # fmt: skip # noqa: E701
        group = ordered[index : index + batch]
        index += len(group)
        requests = _leader_requests(group, ranges)
        for row, bars in read_distinct_windows(db, requests):
            for candidate in verified_price_candidates([(row, bars)], options, feature):
                exact = score(candidate)
                # Store identity and exact rank only. The K winners are reloaded
                # in this same snapshot after all higher bounds have been tested.
                ranked.append(
                    ScoredStart(
                        (-exact.score, exact.distance, candidate.candidate_id),
                        (
                            chart_identity(candidate.listing, candidate.interval),
                            candidate.start_time,
                            candidate.end_time,
                        ),
                        row,
                    )
                )
        ranked.sort(key=lambda r: r.key)
        selected = diverse_prefix(ranked, options.top_k, lambda r: r.window)
        unseen = max(
            leaders.omitted, ordered[index]["upper"] if index < len(ordered) else -inf
        )
        if unseen + _MARGIN < leaders.minimum_score or (
            len(selected) == options.top_k and -selected[-1].key[0] > unseen + _MARGIN
        ):
            candidates = verified_price_candidates(
                read_distinct_windows(db, [r.request for r in selected]),
                options,
                feature,
            )
            monitoring = current_monitoring()
            if monitoring is not None: monitoring.candidates.observe(len(ranked))  # fmt: skip # noqa: E701
            return select_diverse_results([score(c) for c in candidates], options.top_k)
        batch = min(batch * 2, 256)
    if len(ordered): return None  # fmt: skip # noqa: E701
    monitoring = current_monitoring()
    if monitoring is not None: monitoring.candidates.observe(0)  # fmt: skip # noqa: E701
    return []


def certify_price_history(
    db,
    feature,
    interval,
    options,
    alignment,
    score,
    check_ready,
    minimum_score=0.0,
    *,
    reserve_seconds=15,
    indexed_single_interval=False,
):
    # DeadlineConnection sets statement_timeout with SELECT. Set isolation on
    # the fresh transaction before that first statement acquires a snapshot.
    db.raw_connection.execute(
        "set transaction isolation level repeatable read, read only"
    )
    intervals = options.candidate_intervals or (interval,)
    targets = retrieval_targets(feature, intervals, options)
    sizes = [size for size, _ in targets]
    if options.channel_pattern.measured_image and len(intervals) > 1:
        allowed = {iv for _, group in targets for iv in group}
        intervals = tuple(iv for iv in intervals if iv in allowed)
    if not sizes: return None  # fmt: skip # noqa: E701
    blocks = HistoryBlocks(options)
    weights = options.channel_pattern.weights
    image = (
        len(options.channel_pattern.columns) == 1
        or options.channel_pattern.measured_image
    )
    samples = 0
    mixed = (
        options.end_time_to is not None
        and (
            indexed_single_interval
            or len(intervals) > 1
            or (options.start_time_from is not None and not image)
        )
        and bool(
            weights.candle_shape
            or weights.wick
            or weights.volume_pattern
            or weights.volatility
        )
    )
    budget = (
        _MAX_MIXED_BYTES if mixed and options.start_time_from is None else _MAX_BYTES
    )
    compact_allowed = not mixed or options.start_time_from is not None
    ranges = []
    bars = 0
    # Minute eligibility restricts the first catalog probe to four listings.
    # A broad mixed request can exceed the budget before probing longer intervals.
    for minute_only in (True, False):
        group = [
            iv.value
            for iv in intervals
            if (iv in SUPPORTED_SHORT_INTERVALS) == minute_only
        ]
        if not group: continue  # fmt: skip # noqa: E701
        for row in history_ranges(db, options, group):
            code = row["history_interval"]
            count = (row["last_open"] - row["first_open"]) // interval_duration(
                code
            ) + 1
            if count < min(sizes) or not _supports_interval(row, code): continue  # fmt: skip # noqa: E701
            if image:
                samples += sum(
                    max(0, count - n + 1)
                    * max(
                        n, feature.window_size, len(options.channel_pattern.columns[0])
                    )
                    for n in sizes
                )
                if samples > MAX_WEIGHTED_SAMPLES: return None  # fmt: skip # noqa: E701
            ranges.append(dict(row, interval_code=code))
            bars += count + ceil(count / _BLOCK) * max(sizes)
        projected_bytes = bars * (
            blocks.tick_type.itemsize if compact_allowed else blocks.dtype.itemsize
        )
        if projected_bytes > budget: return None  # fmt: skip # noqa: E701
    blocks.prefer_dense = (
        mixed and compact_allowed and bars * blocks.dtype.itemsize > budget
    )
    if blocks.prefer_dense and weights.volume_pattern >= (
        weights.price_shape + weights.candle_shape + weights.wick + weights.volatility
    ):
        # The volume moment bound still includes the maximum DTW contribution.
        # Resolve that contribution only when scoring the global finalists.
        alignment = None
    remaining_bars = bars
    check_ready(db, sizes)
    screens = {
        size: None
        if image
        else (MixedHistoryBounds if mixed else PriceHistoryBounds)(
            feature, options.channel_pattern, size
        )
        for size in sizes
    }
    leaders = HistoryLeaders(minimum_score)

    for series, row in enumerate(ranges):
        step = interval_duration(row["interval_code"])
        lo = row["first_open"]
        stop = row["last_open"] + _MICROSECOND
        while lo < stop:
            if remaining_timeout_seconds(reserve_seconds) < reserve_seconds: return _partial_history(db, blocks, leaders, ranges, feature, options)  # fmt: skip # noqa: E701
            hi = min(lo + _BLOCK * step, stop)
            limit = _BLOCK + max(sizes)
            # Switch back to cheaper packets as soon as earlier savings cover
            # the remaining history. Allow for run headers and off-grid timestamps.
            available = budget - blocks.bytes_read - _BLOCK * blocks.dtype.itemsize
            blocks.compact = (
                compact_allowed and remaining_bars * blocks.dtype.itemsize > available
            )
            blocks.ticks = remaining_bars * blocks.values_type.itemsize > available
            data = blocks.read(
                db, row, lo, min(hi + (max(sizes) - 1) * step, stop), limit
            )
            remaining_bars -= ceil((hi - lo) / step) + max(sizes)
            lo = hi
            if len(data) > limit: return None  # fmt: skip # noqa: E701
            if blocks.bytes_read > budget: return _partial_history(db, blocks, leaders, ranges, feature, options)  # fmt: skip # noqa: E701
            if len(data) < min(sizes): continue  # fmt: skip # noqa: E701
            if not _screen_block(
                data,
                series,
                row,
                (hi - _EPOCH) // _MICROSECOND,
                feature,
                options,
                screens,
                alignment,
                leaders,
            ):
                return None
    with measure_stage("reranking"):
        ranked = _rank_leaders(
            db, leaders, ranges, feature, options, score, reserve_seconds
        )
    if ranked is None: return _partial_history(db, blocks, leaders, ranges, feature, options)  # fmt: skip # noqa: E701
    return ranked
