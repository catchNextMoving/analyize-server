"""Share overlapping native index reads while checking more distinct minute events."""

from bisect import bisect_left
from datetime import UTC, datetime, timedelta
from itertools import groupby

from app.market_data.intervals import interval_duration
from app.similarity_search.adapters.postgres_rows import (
    _is_complete_candidate_window,
    _iter_completed_candidate_candles,
)


def _read_groups(rows):
    def series(row): return row["market_symbol_id"], row["interval_code"]  # fmt: skip

    ordered = sorted(rows, key=lambda row: (*series(row), row["window_start_time"]))
    groups = []
    for _, listing_rows in groupby(ordered, key=series):
        request = None
        for row in listing_rows:
            if request is None or row["window_start_time"] > request["window_end_time"]:
                request = dict(row)
                members = []
                groups.append((request, members))
            request["window_end_time"] = max(
                request["window_end_time"], row["window_end_time"]
            )
            members.append(row)
    return groups


def _time_bucket(row):
    size = row["window_size"]
    step = interval_duration(row["interval_code"]) * max(1, size // 8)
    return (
        row["market_symbol_id"],
        row["interval_code"],
        size,
        (row["window_start_time"] - datetime(1970, 1, 1, tzinfo=UTC)) // step,
    )


def distinct_index_rows(selected, proposals, max_bars, max_windows, top_k):
    # Preserve the original shortlist. Reuse only the budget saved by fetching
    # its intersecting candles once. Charge extras as if none of them overlap.
    available = max_bars
    for request, _ in _read_groups(selected):
        span = request["window_end_time"] - request["window_start_time"]
        step = interval_duration(request["interval_code"])
        available -= (span + step - timedelta(microseconds=1)) // step
    limit = min(max_windows, len(selected) + 8 * top_k)
    seen = {_time_bucket(row) for row in selected}
    new_buckets = {}
    rows = selected.copy()
    # proposals are already in the deterministic index-error order.
    for row in proposals:
        if len(rows) >= limit: break  # fmt: skip # noqa: E701
        if row["window_size"] > available: continue  # fmt: skip # noqa: E701
        bucket = _time_bucket(row)
        if bucket in seen: continue  # fmt: skip # noqa: E701
        seen.add(bucket)
        new_buckets[bucket] = row["window_start_time"]
        rows.append(row)
        available -= row["window_size"]

    # Adjacent starts can exchange places under exact scoring. The second
    # compressed nominee in a newly represented bucket shares nearly all bars.
    for row in proposals:
        if len(rows) >= max_windows or not new_buckets: break  # fmt: skip # noqa: E701
        bucket = _time_bucket(row)
        anchor = new_buckets.get(bucket)
        if anchor is None or row["window_start_time"] == anchor: continue  # fmt: skip # noqa: E701
        step = interval_duration(row["interval_code"])
        extension = (
            abs(row["window_start_time"] - anchor) + step - timedelta(microseconds=1)
        ) // step
        if extension > available: continue  # fmt: skip # noqa: E701
        rows.append(row)
        available -= extension
        del new_buckets[bucket]
    return rows


def complementary_index_rows(primary, alternate, max_bars, max_windows):
    def key(row): return row["market_symbol_id"], row["interval_code"], row["window_size"], row["window_start_time"]  # fmt: skip

    seen = {key(row) for row in primary}
    extra = [row for row in alternate if key(row) not in seen][
        : max_windows - len(primary)
    ]
    if not extra: return primary  # fmt: skip # noqa: E701

    def fits(count):
        bars = 0
        for row, _ in _read_groups([*primary, *extra[:count]]):
            duration = row["window_end_time"] - row["window_start_time"]
            step = interval_duration(row["interval_code"])
            bars += (duration + step - timedelta(microseconds=1)) // step
        return bars <= max_bars

    # Keep every incumbent. Pay for the alternative ordering only from the
    # native candles saved by joining overlapping reads across both lists.
    if fits(len(extra)): return [*primary, *extra]  # fmt: skip # noqa: E701
    low, high = 0, len(extra)
    while high - low > 1:
        middle = (low + high) // 2
        if fits(middle): low = middle  # fmt: skip # noqa: E701
        else: high = middle  # fmt: skip # noqa: E701
    return [*primary, *extra[:low]]


def read_distinct_windows(connection, rows):
    groups = _read_groups(rows)
    requests = [request for request, _ in groups]
    spans = _iter_completed_candidate_candles(connection, requests)
    for (_, members), candles in zip(groups, spans, strict=True):
        opens = [bar.open_time for bar in candles]
        for row in members:
            first = bisect_left(opens, row["window_start_time"])
            stop = bisect_left(opens, row["window_end_time"], lo=first)
            if stop - first != row["window_size"]: continue  # fmt: skip # noqa: E701
            window = candles[first:stop]
            if _is_complete_candidate_window(row, window): yield row, window  # fmt: skip # noqa: E701
