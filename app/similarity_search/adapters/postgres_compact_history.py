"""Read an unpublished single-file history within the sampled ranges' wire budget."""

from datetime import UTC, datetime, timedelta
from itertools import groupby
from operator import itemgetter

import numpy as np
from psycopg.types.multirange import Multirange
from psycopg.types.range import Range

from app.market_data.intervals import interval_duration
from app.shared.external_io import RepositoryInvalidResponse

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MICROSECOND = timedelta(microseconds=1)
_PG_EPOCH_MICROS = (datetime(2000, 1, 1, tzinfo=UTC) - _EPOCH) // _MICROSECOND


def compact_requests(full, sampled, fields):
    """Replace blocks only where at least every other start and the payload can fit."""
    by_market = {
        market: list(rows)
        for market, rows in groupby(
            sorted(sampled.requests, key=itemgetter("market_symbol_id")),
            key=itemgetter("market_symbol_id"),
        )
    }
    requests = []
    for row in full.requests:
        blocks = by_market[row["market_symbol_id"]]
        (size,) = row["native_sizes"]
        span = row["bar_count"]
        block_bars = sum(block["bar_count"] for block in blocks)
        available = block_bars - (size - 1) * len(blocks)
        if (
            len(blocks) == 1
            or (span - size + 2) // 2 > available
            or span * (8 * fields) + 13 > block_bars * (8 * fields + 16)
        ):
            requests.extend(blocks)
        else:
            requests.append(dict(row, sampled_blocks=blocks))
    return requests


def sampled_start_count(row, stamps, valid, size):
    """Count exactly the eligible starts evaluated by the four original blocks."""
    count = 0
    for block in row["sampled_blocks"]:
        first = (block["first_open"] - _EPOCH) // _MICROSECOND
        last = (block["last_open"] - _EPOCH) // _MICROSECOND
        left = stamps.searchsorted(first)
        stop = stamps.searchsorted(last, side="right") - size + 1
        if stop > left: count += np.count_nonzero(valid[left:stop])  # fmt: skip # noqa: E701
    return int(count)


def _unpack(raw, fields, step):
    count = raw["bar_count"]
    runs = np.frombuffer(
        raw["runs"] or b"", dtype=[("first", ">i4"), ("open", ">i8"), ("late", "u1")]
    )
    starts = runs["first"].astype(np.int64)
    lengths = np.diff(np.r_[starts, count])
    dtype = [(name, ">f8") for name in fields]
    records = np.frombuffer(raw["prices"] or b"", dtype=dtype)
    if (
        len(records) != count
        or np.any(runs["late"] > 1)
        or np.any(lengths <= 0)
        or (count and (not len(starts) or starts[0] != 0))
        or (not count and len(starts))
    ):
        raise RepositoryInvalidResponse("invalid compact history")
    step_us = step // _MICROSECOND
    offsets = np.arange(count, dtype=np.int64) * step_us
    stamps = offsets + np.repeat(
        runs["open"] + _PG_EPOCH_MICROS - starts * step_us, lengths
    )
    return stamps, records, np.repeat(runs["late"].astype(bool), lengths)


def read_compact_history(connection, batch, fields, end):
    """Return exact float8 values, original opens and the actual close-cutoff predicate."""
    step = interval_duration(batch[0]["interval_code"])
    values = " || ".join(
        f"float8send(coalesce({name}::float8, 'NaN'::float8))" for name in fields
    )
    # Consecutive opens with the same close-cutoff predicate share a timestamp.
    # Each run has a four-byte row offset, an eight-byte timestamp and a boolean.
    # HAVING prevents sending an oversized payload for heavily gapped listings.
    sql = f"""
        select history.* from unnest(%s::bigint[], %s::text[], %s::timestamptz[], %s::timestamptz[],
                                     %s::timestamptz[], %s::tstzmultirange[])
        with ordinality as request(id, iv, first_open, last_open, cutoff, sampled, ord)
        left join lateral (
            select count(*) as bar_count, string_agg({values}, ''::bytea order by open_time) as prices,
                   string_agg(int4send(position) || timestamptz_send(open_time) || boolsend(unpublished),
                              ''::bytea order by open_time) filter (where boundary) as runs
            from (
                select *, (row_number() over w - 1)::int as position, close_time > request.cutoff as unpublished,
                       (open_time is distinct from lag(open_time) over w + %s::interval
                        or (close_time > request.cutoff) is distinct from (lag(close_time) over w > request.cutoff)) as boundary
                from kline_candle where market_symbol_id=request.id and interval_code=request.iv
                  and open_time between request.first_open and request.last_open
                  and close_time>open_time and close_time<current_timestamp and (%s::timestamptz is null or close_time<=%s)
                window w as (order by open_time)
            ) candles
            having count(*) * {8 * len(fields)} + 13 * count(*) filter (where boundary)
                <= {8 * len(fields) + 16} * count(*) filter (where open_time <@ request.sampled)
        ) history on true order by request.ord"""
    params = [
        [row[key] for row in batch]
        for key in ("market_symbol_id", "interval_code", "first_open", "last_open")
    ]
    cutoffs = [
        _EPOCH + row["index_cutoffs"][row["native_sizes"][0]] * _MICROSECOND
        for row in batch
    ]
    sampled_ranges = [
        Multirange(
            [
                Range(b["first_open"], b["last_open"], "[]")
                for b in row["sampled_blocks"]
            ]
        )
        for row in batch
    ]
    rows = connection.execute(
        sql, (*params, cutoffs, sampled_ranges, step, end, end)
    ).fetchall()
    for raw in rows:
        yield _unpack(raw, fields, step) if raw["bar_count"] is not None else None
