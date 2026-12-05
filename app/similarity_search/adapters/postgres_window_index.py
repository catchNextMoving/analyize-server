"""Augment V2 with compact native windows, then verify every proposal in PostgreSQL."""

import logging
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta
from functools import cache

import numpy as np

from app.core.deadline import SearchDeadlineExceeded, remaining_timeout_seconds
from app.market_data.intervals import interval_duration
from app.similarity_search.adapters.native_bar_index import (
    BAR_INDEX,
    start_bar_index,
    supports_measured_neighbors,
)
from app.similarity_search.adapters.postgres_bounded_windows import (
    _LISTING_COLUMNS,
    _catalog_filter,
    history_ranges,
)
from app.similarity_search.adapters.postgres_channel_windows import (
    _has_volume_filters,
    bounded_channel_scope,
)
from app.similarity_search.adapters.postgres_compact_history import compact_requests
from app.similarity_search.adapters.postgres_index_projection import (
    projected_index_candidates,
)
from app.similarity_search.adapters.postgres_index_windows import (
    complementary_index_rows,
    distinct_index_rows,
    read_distinct_windows,
)
from app.similarity_search.adapters.postgres_projected_windows import (
    _EPOCH,
    _MICROSECOND,
    _source_overlap_bounds,
    projected_price_candidates,
    verified_price_candidates,
)
from app.similarity_search.adapters.postgres_rows import (
    _is_complete_candidate_window,
    _iter_completed_candidate_candles,
)
from app.similarity_search.adapters.window_index_features import (
    DETAIL_TYPE,
    INDEX_VERSION,
    MAX_CHUNK_WINDOWS,
    WINDOW_TYPE,
    WindowIndexQuery,
)
from app.similarity_search.adapters.window_index_pages import (
    PAGE_BOUNDS,
    PAGE_RECORD,
    PAGE_WINDOWS,
    PageQuery,
)
from app.similarity_search.policy import SUPPORTED_SHORT_INTERVALS

logger = logging.getLogger(__name__)
# The optional broad index scan shares the request deadline with native hydration and ranking.
_RANKING_RESERVE_SECONDS = 10.0
_LEADER = np.dtype([("error", "<f8"), ("id", "<i8"), ("start", "<i8")])


def _micros(stamp): return (stamp-_EPOCH)//_MICROSECOND  # fmt: skip


def _eligible(data, options, exclusion, size):
    valid = np.ones(len(data), dtype=bool)
    if options.start_time_from is not None: valid &= data["start"]>=_micros(options.start_time_from)  # fmt: skip # noqa: E701
    if options.end_time_to is not None: valid &= data["end"]<=_micros(options.end_time_to)  # fmt: skip # noqa: E701
    if exclusion: valid &= (data["start"]>=exclusion[1]) | (data["end"]<=exclusion[0])  # fmt: skip # noqa: E701
    avg, peak = data["avg_quote"], data["max_quote"]
    for value, threshold in (
        (avg, options.min_avg_quote_volume),
        (peak, options.min_max_quote_volume),
        (avg * size, options.min_total_quote_volume),
    ):
        if threshold is not None: valid &= (value>=threshold) | np.isclose(value,threshold,rtol=1e-12,atol=1e-300)  # fmt: skip # noqa: E701
    if options.min_volume_spike_ratio is not None:
        spike = np.divide(peak, avg, out=np.zeros_like(avg), where=avg > 0)
        valid &= np.isfinite(peak) & (
            (spike >= options.min_volume_spike_ratio)
            | np.isclose(spike, options.min_volume_spike_ratio, rtol=1e-12, atol=1e-300)
            | ((peak > 0) & (avg < np.finfo(float).tiny))
            | np.isinf(avg)
        )
    return data[valid] if not valid.all() else data


def _page_records(db, payload, count, page_query, cutoff):
    bounds = np.frombuffer(payload, dtype=PAGE_BOUNDS)
    if not 0 < len(bounds) <= 2 * ((count + PAGE_WINDOWS - 1) // PAGE_WINDOWS): raise ValueError("incompatible page bounds")  # fmt: skip # noqa: E701
    pages = page_query.pages(bounds, cutoff)
    if not len(pages): return np.empty(0, dtype=PAGE_RECORD)  # fmt: skip # noqa: E701
    placeholders = ",".join("?" for _ in pages)
    records = []
    for (blob,) in db.execute(
        f"select payload from pages where id in ({placeholders}) order by id",
        tuple(map(int, pages)),
    ):
        if not isinstance(blob,bytes) or not 0<len(blob)<=PAGE_WINDOWS*PAGE_RECORD.itemsize or len(blob)%PAGE_RECORD.itemsize: raise ValueError("incompatible window page")  # fmt: skip # noqa: E701
        records.append(blob)
    if len(records) != len(pages): raise ValueError("missing window page")  # fmt: skip # noqa: E701
    result = np.frombuffer(b"".join(records), dtype=PAGE_RECORD)
    if len(result) > count or (len(pages) == len(bounds) and len(result) != count): raise ValueError("incompatible page count")  # fmt: skip # noqa: E701
    return result


def _update_leaders(leaders, errors, starts, market_id, cutoff, limit):
    eligible = np.isfinite(errors) & (errors <= cutoff)
    if not eligible.any(): return leaders  # fmt: skip # noqa: E701
    local = np.empty(eligible.sum(), dtype=_LEADER)
    local["error"] = errors[eligible]
    local["id"] = market_id
    local["start"] = starts[eligible]
    merged = np.concatenate((leaders, local))
    order = np.lexsort((merged["start"], merged["id"], merged["error"]))
    return merged[order[:limit]]


def _shortlist(
    db,
    catalog,
    feature,
    interval,
    size,
    options,
    limit,
    outer_cutoff,
    coverage,
    alternatives=None,
    turn_cutoff=float("inf"),
):
    db.execute("begin")
    meta = db.execute("select version,interval,size,through from manifest").fetchone()
    if not meta or meta[0] not in (1,2,INDEX_VERSION) or meta[1:3] != (interval.value,size): return []  # fmt: skip # noqa: E701
    paged = meta[0] >= 3
    weights = options.channel_pattern.weights
    detailed = (
        meta[0] >= 2
        and options.channel_pattern.channel == "weighted"
        and bool(weights.candle_shape or weights.wick or weights.volume_pattern)
    )
    if paged or not detailed:
        query_chunks = "select count,payload,first,null,null from chunks where id=? and first<=? and last>=? order by first"
    else:
        query_chunks = "select c.count,c.payload,c.first,d.bars,d.offsets from chunks c join details d using(id,first) where c.id=? and c.first<=? and c.last>=? order by c.first"
    query = WindowIndexQuery(feature, options.channel_pattern, size)
    page_query = PageQuery(query, detailed) if paged else None
    leaders = np.empty(0, dtype=_LEADER)
    turns = np.empty(0, dtype=_LEADER)
    lo = _micros(options.start_time_from) if options.start_time_from else -(2**63)
    hi = _micros(options.end_time_to) if options.end_time_to else 2**63 - 1
    interrupted = False
    for market_id, symbol, market in db.execute(
        "select id,symbol,market from listings order by id"
    ):
        if interrupted: break  # fmt: skip # noqa: E701
        row = catalog.get(market_id)
        if row is None or (row["symbol"],row["market_type"])!=(symbol,market): continue  # fmt: skip # noqa: E701
        exclusion = _source_overlap_bounds(
            dict(row, interval_code=interval.value), options.query_window_exclusion
        )
        for count, payload, first, bar_blob, offset_blob in db.execute(
            query_chunks, (market_id, hi, lo)
        ):
            if (
                len(options.candidate_intervals) > 1
                and remaining_timeout_seconds(_RANKING_RESERVE_SECONDS)
                < _RANKING_RESERVE_SECONDS
            ):
                interrupted = True
                break
            remaining_timeout_seconds(1.0)
            if (
                not isinstance(count, int)
                or not 0 < count <= MAX_CHUNK_WINDOWS
                or not isinstance(payload, bytes)
                or (not paged and len(payload) != count * WINDOW_TYPE.itemsize)
            ):
                raise ValueError("incompatible window index chunk")
            cutoff = (
                min(outer_cutoff, leaders["error"][-1])
                if len(leaders) == limit
                else outer_cutoff
            )
            coarse_cutoff = cutoff
            if alternatives is not None:
                alternate_cutoff = (
                    min(turn_cutoff, turns["error"][-1])
                    if len(turns) == limit
                    else turn_cutoff
                )
                cutoff = max(coarse_cutoff, alternate_cutoff)
            all_windows = (
                _page_records(db, payload, count, page_query, cutoff)
                if paged
                else np.frombuffer(payload, dtype=WINDOW_TYPE)
            )
            data = _eligible(all_windows, options, exclusion, size)
            if not len(data): continue  # fmt: skip # noqa: E701
            detail = None
            if detailed:
                if paged:
                    stored = db.execute(
                        "select bars from details where id=? and first=?",
                        (market_id, first),
                    ).fetchone()
                    if stored is None: raise ValueError("missing native bar payload")  # fmt: skip # noqa: E701
                    bar_blob = stored[0]
                    offsets = data["offset"]
                else:
                    if not isinstance(offset_blob,bytes) or len(offset_blob)!=2*count: raise ValueError("incompatible native offsets")  # fmt: skip # noqa: E701
                    offsets = np.frombuffer(offset_blob, dtype="<u2")
                    if len(data)!=count: offsets = offsets[np.searchsorted(all_windows["start"],data["start"])]  # fmt: skip # noqa: E701
                if not isinstance(bar_blob,bytes): raise ValueError("incompatible native bar payload")  # fmt: skip # noqa: E701
                bars = np.frombuffer(bar_blob, dtype=DETAIL_TYPE)
                if len(bars)>MAX_CHUNK_WINDOWS+size-1 or int(offsets.max())+size>len(bars): raise ValueError("invalid native window offsets")  # fmt: skip # noqa: E701
                detail = bars, offsets
            ix, errors = query.errors(data, cutoff, detail)
            starts = data["start"][ix]
            leaders = _update_leaders(
                leaders, errors, starts, market_id, coarse_cutoff, limit
            )
            if alternatives is not None:
                possible = errors <= alternate_cutoff
                if possible.any():
                    adjusted = query.turn_errors(data[ix[possible]], errors[possible])
                    turns = _update_leaders(
                        turns,
                        adjusted,
                        starts[possible],
                        market_id,
                        alternate_cutoff,
                        limit,
                    )
    step = interval_duration(interval)

    def proposals(entries):
        for error, market_id, stamp in entries:
            start = _EPOCH + int(stamp) * timedelta(microseconds=1)
            yield dict(
                catalog[int(market_id)],
                index_error=float(error),
                interval_code=interval.value,
                window_size=size,
                window_start_time=start,
                window_end_time=start + size * step,
            )

    if alternatives is not None: alternatives.extend(proposals(turns))  # fmt: skip # noqa: E701
    # Completed chunks can still nominate live finalists when this file did not finish.
    if not interrupted and coverage is not None and isinstance(meta[3], str):
        cutoff = datetime.fromisoformat(meta[3])
        if cutoff.utcoffset() is not None: coverage[interval, size] = cutoff  # fmt: skip # noqa: E701
    return list(proposals(leaders))


def _read_shortlist(
    path,
    catalog,
    feature,
    interval,
    size,
    options,
    limit,
    outer_cutoff=float("inf"),
    coverage=None,
    alternatives=None,
    turn_cutoff=float("inf"),
):
    try:
        with closing(
            sqlite3.connect(
                path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.25
            )
        ) as db:
            db.execute("pragma mmap_size=2147418112")
            db.setlimit(
                sqlite3.SQLITE_LIMIT_LENGTH,
                (MAX_CHUNK_WINDOWS + 1) * WINDOW_TYPE.itemsize,
            )
            return _shortlist(
                db,
                catalog,
                feature,
                interval,
                size,
                options,
                limit,
                outer_cutoff,
                coverage,
                alternatives,
                turn_cutoff,
            )
    except SearchDeadlineExceeded: raise  # fmt: skip # noqa: E701
    except (sqlite3.Error, OSError, ValueError, OverflowError) as exc:
        logger.warning(
            "native window index unavailable",
            extra={
                "interval": interval.value,
                "window_size": size,
                "error_type": type(exc).__name__,
            },
        )
        return []


def _budgeted_rows(proposals, max_bars, max_windows):
    proposals.sort(
        key=lambda row: (
            row["index_error"],
            row["market_symbol_id"],
            row["interval_code"],
            row["window_size"],
            row["window_start_time"],
        )
    )
    selected = []
    for row in proposals:
        if row["window_size"] > max_bars: continue  # fmt: skip # noqa: E701
        selected.append(row)
        max_bars -= row["window_size"]
        if not max_bars or len(selected) == max_windows: break  # fmt: skip # noqa: E701
    return selected


def _competitive_cutoff(proposals, size, max_bars, max_windows):
    # If a window of this size still fits, every earlier window no larger
    # than it must also have fitted. Equal errors stay eligible for tie order.
    bars_left, windows_left = max_bars, max_windows
    for row in sorted(proposals, key=lambda item: item["index_error"]):
        if row["window_size"] > size: continue  # fmt: skip # noqa: E701
        bars_left -= row["window_size"]
        windows_left -= 1
        if bars_left < size or not windows_left: return row["index_error"]  # fmt: skip # noqa: E701
    return float("inf")


_TAIL_PRICE_SAMPLES = 256_000_000


def _sampled_history(rows, step, size, fraction):
    # Keep a contiguous block in each quarter of every listing's own history.
    # Short histories stay intact, including those of delisted symbols.
    for row in rows:
        first = row["first_open"]
        count = (row["last_open"] - first) // step + 1
        quarter = count // 4
        if quarter <= size:
            yield row
            continue
        for part in range(4):
            start = part * quarter
            stop = count if part == 3 else start + quarter
            kept = (stop - start) * fraction // 64 + size
            left = max(start, stop - kept)
            yield dict(
                row, first_open=first + left * step, last_open=first + (stop - 1) * step
            )


def _tail_scope(targets, options, read_history, feature_size):
    def bounded(histories, stride=1):
        return bounded_channel_scope(
            targets,
            options,
            histories,
            _TAIL_PRICE_SAMPLES,
            include_close_time=True,
            feature_size=feature_size,
            stride=stride,
        )

    complete = bounded(read_history)
    if complete is not None: return complete  # fmt: skip # noqa: E701
    # When raw history fits, distribute the available calculations over dates
    # before dropping entire blocks of otherwise eligible multiscale windows.
    if len(targets) > 1:
        for stride in (2, 4, 8):
            scope = bounded(read_history, stride)
            if scope is not None: return scope  # fmt: skip # noqa: E701
    largest = {}
    for size, intervals in targets:
        for iv in intervals: largest[iv] = max(size, largest.get(iv, 0))  # fmt: skip # noqa: E701
    # Range metadata alone determines every cost limit. Increase the sampled
    # fraction until the next increment would exceed the original scan budget.
    low, high = 1, 63
    best = None
    while low <= high:
        remaining_timeout_seconds(1.0)
        fraction = (low + high) // 2
        scope = bounded(
            lambda iv, fraction=fraction: _sampled_history(
                read_history(iv), interval_duration(iv), largest[iv], fraction
            )
        )
        if scope is None: high = fraction - 1  # fmt: skip # noqa: E701
        else:
            best = scope
            low = fraction + 1
    if best is None or len(targets) != 1 or len(targets[0][1]) != 1: return best  # fmt: skip # noqa: E701
    pattern = options.channel_pattern
    weighted = pattern.channel == "weighted"
    if not weighted and not (pattern.channel == "chart_price" and len(pattern.columns) == 4): return best  # fmt: skip # noqa: E701
    full = bounded(read_history, stride=4)
    if full is None: return best  # fmt: skip # noqa: E701
    fields = 4 + int(weighted or _has_volume_filters(options))
    return replace(best, requests=compact_requests(full, best, fields))


def _unpublished_candidates(connection, coverage, catalog, feature, options):
    if not coverage or options.channel_pattern is None: return []  # fmt: skip # noqa: E701
    end = (
        options.end_time_to
        or connection.execute("select current_timestamp as now").fetchone()["now"]
    )
    if options.start_time_from is not None and options.start_time_from >= end: return []  # fmt: skip # noqa: E701
    pending = {}
    for (interval, size), cutoff in coverage.items():
        if cutoff < end: pending.setdefault(interval, {})[size] = cutoff  # fmt: skip # noqa: E701
    if not pending: return []  # fmt: skip # noqa: E701

    @cache
    def live_history(interval):
        cutoffs = pending[interval]
        step = interval_duration(interval)
        first = min(cutoff - size * step for size, cutoff in cutoffs.items())
        if options.start_time_from is not None: first = max(first, options.start_time_from)  # fmt: skip # noqa: E701
        effective = replace(options, start_time_from=first, end_time_to=end)
        cutoff_micros = {size: _micros(cutoff) for size, cutoff in cutoffs.items()}
        earliest = min(cutoffs.values())
        return [
            dict(row, index_cutoffs=cutoff_micros)
            for row in history_ranges(connection, effective, [interval.value])
            if row["market_symbol_id"] in catalog
            and row["last_open"] + step >= earliest
        ]

    # An old snapshot may leave years of raw history. Bound the combined
    # queries across all stale files before reading candle payloads.
    targets = [(size, (iv,)) for iv, sizes in pending.items() for size in sizes]
    scope = _tail_scope(targets, options, live_history, feature.window_size)
    if scope is None or not scope.requests: return []  # fmt: skip # noqa: E701
    candidates = projected_price_candidates(
        connection, scope.requests, options, feature
    )
    return [c for c in candidates if c.end_time > coverage[c.interval, c.window_size]]


def supports_native_nominations(root, options):
    pattern = options.channel_pattern
    if not pattern or len(pattern.columns)!=4 or not pattern.weights: return False  # fmt: skip # noqa: E701
    if not root or not (root/BAR_INDEX).is_file(): return False  # fmt: skip # noqa: E701
    intervals = options.candidate_intervals
    if options.start_time_from is not None and not (pattern.measured_image and options.end_time_to is not None and len(intervals)>1): return False  # fmt: skip # noqa: E701
    if len(intervals)<2 and not (intervals and options.end_time_to is not None and not pattern.measured_image): return False  # fmt: skip # noqa: E701
    weights = pattern.weights
    return bool(
        weights.candle_shape
        or weights.wick
        or weights.volume_pattern
        or weights.volatility
    )


def start_native_nominations(connection, root, feature, targets, options):
    if not supports_native_nominations(root, options): return None  # fmt: skip # noqa: E701
    where, params = _catalog_filter(
        options,
        minute_only=all(
            iv in SUPPORTED_SHORT_INTERVALS for _, group in targets for iv in group
        ),
    )
    catalog = {
        r["market_symbol_id"]: r
        for r in connection.execute(
            f"select {_LISTING_COLUMNS} from market_symbol catalog where {where}",
            params,
        ).fetchall()
    }
    if not catalog or any(r["exchange"]!="BINANCE" or r["asset_class"]!="crypto" or r["market_type"] not in ("SPOT","USD_M_FUTURES") for r in catalog.values()): return None  # fmt: skip # noqa: E701
    return start_bar_index(root, feature, targets, options, catalog)


def finish_native_nominations(connection, search, feature, options, alignment):
    rows = search.proposals()
    if not rows: return None  # fmt: skip # noqa: E701
    # The local score is a proxy. Reread live OHLCV, check filters and
    # the full native shape before placing candidates in the scalar ranker.
    wide = _budgeted_rows(rows, 393216, 4096)
    candidates = projected_index_candidates(
        connection, wide, feature, options, alignment
    )
    candidates.extend(
        _unpublished_candidates(
            connection, search.cutoffs, search.catalog, feature, options
        )
    )
    return candidates or None


def window_index_candidates(
    connection, root, feature, targets, options, *, alignment=None
):
    paths = [
        (size, iv, root / f"{iv.value}-{size}.sqlite3")
        for size, intervals in targets
        for iv in intervals
    ]
    paths = [(size, iv, path) for size, iv, path in paths if path.is_file()]
    if not paths: return []  # fmt: skip # noqa: E701
    where, params = _catalog_filter(
        options, minute_only=all(iv in SUPPORTED_SHORT_INTERVALS for _, iv, _ in paths)
    )
    catalog = {
        row["market_symbol_id"]: row
        for row in connection.execute(
            f"select {_LISTING_COLUMNS} from market_symbol catalog where {where} and exchange='BINANCE' and asset_class='crypto' and market_type in ('SPOT','USD_M_FUTURES')",
            params,
        ).fetchall()
    }
    if not catalog: return []  # fmt: skip # noqa: E701
    max_bars, max_windows = 98_304, 4096
    weights = options.channel_pattern.weights
    diversify = (
        options.start_time_from is None
        and all(iv in SUPPORTED_SHORT_INTERVALS for _, iv, _ in paths)
        and weights.price_shape > 0
        and not (
            weights.candle_shape
            or weights.wick
            or weights.volatility
            or weights.volume_pattern
        )
    )
    # Minute-only diversification redistributes the original live-read budget.
    broad = len(options.candidate_intervals) > 1
    measured_neighbors = supports_measured_neighbors(feature, options)
    multiplier = 3 if diversify else 1
    if measured_neighbors: multiplier = 2  # fmt: skip # noqa: E701
    proposals = []
    dual_order = (
        options.start_time_from is None
        and len(options.candidate_intervals) > 1
        and len(options.channel_pattern.columns) == 4
        and weights.price_shape > 0
        and not (
            weights.candle_shape
            or weights.wick
            or weights.volume_pattern
            or weights.volatility
        )
        and not diversify
    )
    alternatives = [] if dual_order else None
    turn_bars = 4 * max_bars
    coverage = {}

    def enough_time(): return not broad or remaining_timeout_seconds(_RANKING_RESERVE_SECONDS) >= _RANKING_RESERVE_SECONDS  # fmt: skip

    for size, interval, path in sorted(paths, key=lambda entry: entry[0]):
        if not enough_time(): break  # fmt: skip # noqa: E701
        proposals.extend(
            _read_shortlist(
                path,
                catalog,
                feature,
                interval,
                size,
                options,
                min(max_windows, turn_bars // size)
                if dual_order
                else min(max_windows * multiplier, max_bars * multiplier // size),
                _competitive_cutoff(
                    proposals, size, max_bars * multiplier, max_windows * multiplier
                ),
                coverage,
                alternatives,
                _competitive_cutoff(alternatives, size, turn_bars, max_windows)
                if dual_order
                else float("inf"),
            )
        )
    rows = _budgeted_rows(proposals, max_bars, max_windows)
    if dual_order:
        alternate_rows = _budgeted_rows(alternatives, max_bars, max_windows)
        rows = complementary_index_rows(rows, alternate_rows, max_bars, max_windows)
        complete = read_distinct_windows(connection, rows)
    elif diversify:
        rows = distinct_index_rows(
            rows, proposals, max_bars, max_windows, options.top_k
        )
        complete = read_distinct_windows(connection, rows)
    else:
        windows = _iter_completed_candidate_candles(connection, rows)
        complete = (
            (row, bars)
            for row, bars in zip(rows, windows, strict=True)
            if _is_complete_candidate_window(row, bars)
        )
    selected = verified_price_candidates(complete, options, feature)
    if dual_order and enough_time():
        wide = _budgeted_rows(alternatives, turn_bars, max_windows)
        wide = complementary_index_rows(wide, alternatives, turn_bars, 4 * max_windows)
        selected.extend(
            projected_index_candidates(connection, wide, feature, options, alignment)
        )
    if enough_time(): selected.extend(_unpublished_candidates(connection, coverage, catalog, feature, options))  # fmt: skip # noqa: E701
    if measured_neighbors and enough_time():
        wide = _budgeted_rows(proposals, 2 * max_bars, 2 * max_windows)
        selected.extend(
            projected_index_candidates(
                connection,
                wide,
                feature,
                options,
                alignment,
                radius=2,
                reserve_seconds=15,
            )
        )
    return selected
