"""Screen broader compressed-index nominations on live, full-resolution prices."""

from datetime import UTC, datetime
from itertools import groupby
from math import isnan
from operator import itemgetter

import numpy as np

from app.core.deadline import remaining_timeout_seconds
from app.market_data.intervals import interval_duration
from app.market_data.models import Candle
from app.shared.external_io import RepositoryInvalidResponse
from app.similarity_search.adapters.postgres_channel_windows import (
    _has_volume_filters,
    _history_batches,
)
from app.similarity_search.adapters.postgres_projected_windows import (
    _MICROSECOND,
    _PG_EPOCH_MICROS,
    _eligible_volume_windows,
    _projected_columns,
    _read_records,
    _source_overlap_bounds,
    indexed_price_ranges,
    verified_price_candidates,
)
from app.similarity_search.adapters.projected_weighted_scores import (
    weighted_projection_scores,
)


def projected_index_candidates(
    db, rows, feature, options, alignment, *, radius=1, reserve_seconds=0
):
    requests = sorted(
        indexed_price_ranges(rows, radius, options), key=itemgetter("window_size")
    )
    best = []
    for size, group in groupby(requests, itemgetter("window_size")):
        for batch in _history_batches(group):
            if reserve_seconds and remaining_timeout_seconds(reserve_seconds)<reserve_seconds: break  # fmt: skip # noqa: E701
            fields = (
                "open_price",
                "high_price",
                "low_price",
                "close_price",
                "volume",
                "quote_asset_volume",
            )
            readings = list(
                _read_records(
                    db,
                    batch,
                    ("open_time", "close_time"),
                    fields,
                    options.end_time_to,
                    binary=True,
                )
            )
            prices, volumes, masks, offsets, origins = [], [], [], [], []
            for index, (row, records) in enumerate(zip(batch, readings, strict=True)):
                times = records["open_time"] + _PG_EPOCH_MICROS
                columns, quotes = _projected_columns(
                    records, fields, False, True, 4, True
                )
                count = len(times) - size + 1
                if count < 1: continue  # fmt: skip # noqa: E701
                step = interval_duration(row["interval_code"]) // _MICROSECOND
                gaps = np.cumsum(np.r_[False, np.diff(times) != step])
                eligible = gaps[size - 1 :] == gaps[:count]
                excluded = _source_overlap_bounds(row, options.query_window_exclusion)
                if excluded: eligible &= (times[:count] >= excluded[1]) | (times[size-1:] < excluded[0])  # fmt: skip # noqa: E701
                if _has_volume_filters(options): eligible &= _eligible_volume_windows(quotes, size, options)  # fmt: skip # noqa: E701
                if not eligible.any(): continue  # fmt: skip # noqa: E701
                prices.append(columns)
                volumes.append(quotes)
                # The padded positions prevent a scored window from crossing
                # the join between two separate listings or historical ranges.
                masks.append(np.r_[eligible, np.zeros(size - 1, dtype=bool)])
                offsets.append(np.flatnonzero(eligible))
                origins.append(np.full(int(eligible.sum()), index))
            if not prices: continue  # fmt: skip # noqa: E701
            valid = np.concatenate(masks)
            valid = valid[: len(valid) - size + 1]
            scores = weighted_projection_scores(
                np.concatenate(prices, axis=1),
                np.concatenate(volumes),
                options.channel_pattern,
                feature,
                size,
                valid,
                alignment=alignment,
            )[valid]
            positions, indices = np.concatenate(offsets), np.concatenate(origins)
            for i in np.argsort(-scores, kind="stable")[:512]:
                if np.isfinite(scores[i]):
                    j = indices[i]
                    best.append(
                        (float(scores[i]), batch[j], readings[j], int(positions[i]))
                    )
            best.sort(key=itemgetter(0), reverse=True)
            del best[512:]

    # Each finalist uses exactly the closed bars that passed its range scan.
    # Overlapping winners share immutable Candle objects from the same payload.
    zone = db.raw_connection.info.timezone
    epoch = datetime(2000, 1, 1, tzinfo=UTC)
    cache = {}

    def hydrate(records, i):
        key = id(records), i
        if key not in cache:
            start, end, opening, high, low, closing, volume, quote = records[i].tolist()
            cache[key] = Candle(
                open_time=(epoch + start * _MICROSECOND).astimezone(zone),
                close_time=(epoch + end * _MICROSECOND).astimezone(zone),
                open=opening,
                high=high,
                low=low,
                close=closing,
                volume=volume,
                quote_volume=None if isnan(quote) else quote,
            )
        return cache[key]

    try:
        return verified_price_candidates(
            (
                (row, [hydrate(records, i) for i in range(at, at + row["window_size"])])
                for _, row, records, at in best
            ),
            options,
            feature,
        )
    except (ValueError, OverflowError) as exc:
        raise RepositoryInvalidResponse(
            "invalid candle in projected index range"
        ) from exc
