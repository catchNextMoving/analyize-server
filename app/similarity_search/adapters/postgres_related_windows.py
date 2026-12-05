"""Compare contemporaneous Binance windows after a broad price search finds seeds."""

from collections import defaultdict
from datetime import timedelta
from functools import cache

from app.candle_features.encoding import build_candle_window_feature
from app.core.deadline import remaining_timeout_seconds
from app.market_data.intervals import interval_duration
from app.market_data.shape_identity import shape_symbol, shape_symbol_aliases
from app.similarity_search.adapters.postgres_bounded_windows import (
    _LISTING_COLUMNS,
    _catalog_filter,
    history_ranges,
)
from app.similarity_search.adapters.postgres_index_windows import read_distinct_windows
from app.similarity_search.adapters.postgres_projected_windows import (
    indexed_price_ranges,
    verified_price_candidates,
)
from app.similarity_search.adapters.postgres_rows import _row_to_listing
from app.similarity_search.policy import (
    SUPPORTED_SHORT_INTERVALS,
    is_supported_short_interval_market,
)
from app.similarity_search.scoring_v2 import chart_price_channels, prepare_channel_rms

_MAX_SIBLING_BARS = 65_536
_MAX_CONTEMPORARY_BARS = 131_072
_MAX_DISTINCT_TIMES = 8
_RADIUS = 2


def _covers(row, latest_start, earliest_last_bar):
    return row["first_open"] <= latest_start and row["last_open"] >= earliest_last_bar


def _shared_time_requests(connection, leaders, options):
    groups = defaultdict(set)
    for c in leaders:
        key = c.interval, c.window_size, c.start_time
        groups[key].add(shape_symbol(c.symbol, c.listing.exchange))
    requests = []
    remaining = _MAX_CONTEMPORARY_BARS
    minute_keys = [key for key in groups if key[0] in SUPPORTED_SHORT_INTERVALS]
    if minute_keys:
        # BTC and ETH spot/perpetual are the entire supported minute universe.
        # A second indexed hit at this time is unnecessary evidence to check it.
        limit = remaining // sum(size for _, size, _ in minute_keys)
        where, params = _catalog_filter(options, minute_only=True)
        minute_listings = connection.execute(
            f"select {_LISTING_COLUMNS} from market_symbol catalog where {where} and asset_class='crypto' order by catalog.id limit %s",
            (*params, limit + 1),
        ).fetchall()
        if len(minute_listings) <= limit:
            for interval, size, start in minute_keys:
                end = start + size * interval_duration(interval)
                requests.extend(
                    dict(
                        row,
                        interval_code=interval.value,
                        window_size=size,
                        window_start_time=start,
                        window_end_time=end,
                    )
                    for row in minute_listings
                )
                del groups[interval, size, start]
    # Distinct symbols in the final ranking identify common market moves.
    # Check the most widely shared starts first, using final rank to break ties.
    ordered = sorted(groups.items(), key=lambda item: -len(item[1]))
    for (interval, size, start), symbols in ordered[:_MAX_DISTINCT_TIMES]:
        if len(symbols) < 2: break  # fmt: skip # noqa: E701
        limit = remaining // size
        if not limit: continue  # fmt: skip # noqa: E701
        where, params = _catalog_filter(
            options, minute_only=interval in SUPPORTED_SHORT_INTERVALS
        )
        listings = connection.execute(
            f"""select {_LISTING_COLUMNS} from market_symbol catalog where {where}
                and exchange='BINANCE' and asset_class='crypto' and market_type in ('SPOT','USD_M_FUTURES')
                and exists (select 1 from kline_candle k where k.market_symbol_id=catalog.id
                            and k.interval_code=%s and k.open_time=%s)
                order by catalog.id limit %s""",
            (*params, interval.value, start, limit + 1),
        ).fetchall()
        if len(listings) > limit: continue  # fmt: skip # noqa: E701
        remaining -= len(listings) * size
        end = start + size * interval_duration(interval)
        requests.extend(
            dict(
                row,
                interval_code=interval.value,
                window_size=size,
                window_start_time=start,
                window_end_time=end,
            )
            for row in listings
        )
    return requests


def _related_listing_requests(connection, leaders, options):
    both_markets = not options.market_types or {"SPOT", "USD_M_FUTURES"}.issubset(
        options.market_types
    )
    pattern = options.channel_pattern
    inspect_neighbors = (
        options.start_time_from is not None
        and options.end_time_to is not None
        and len(options.candidate_intervals) == 1
        and pattern is not None
        and pattern.channel in ("chart_price", "weighted")
        and not pattern.measured_image
        and len(pattern.columns) == 4
    )
    if not (both_markets or inspect_neighbors): return []  # fmt: skip # noqa: E701
    # A returned market can be present in the shortlist while its better
    # spot/perpetual sibling at the identical start has no indexed seed.
    aliases = sorted(
        {
            symbol
            for c in leaders
            for symbol in shape_symbol_aliases(c.symbol, "BINANCE")
        }
    )
    where, params = _catalog_filter(options, minute_only=False)
    listings = connection.execute(
        f"select {_LISTING_COLUMNS} from market_symbol catalog where {where} and exchange='BINANCE' and asset_class='crypto' and market_type in ('SPOT','USD_M_FUTURES') and symbol=any(%s) order by id",
        (*params, aliases),
    ).fetchall()
    siblings = defaultdict(list)
    for row in listings: siblings[shape_symbol(row["symbol"],"BINANCE")].append(row)  # fmt: skip # noqa: E701
    requests = []
    for candidate in leaders:
        for row in siblings[shape_symbol(candidate.symbol, "BINANCE")]:
            step = interval_duration(candidate.interval)
            if row["market_type"] != candidate.market_type:
                if not both_markets: continue  # fmt: skip # noqa: E701
                starts = (candidate.start_time,)
            elif (
                inspect_neighbors
                and row["symbol"] == candidate.symbol
                and _row_to_listing(row).listing_id == candidate.listing.listing_id
            ):
                # The index can nominate the correct event one native candle late or early.
                starts = (candidate.start_time - step, candidate.start_time + step)
            else:
                continue
            for start in starts:
                last_open = start + (candidate.window_size - 1) * step
                if options.start_time_from and start < options.start_time_from: continue  # fmt: skip # noqa: E701
                if options.end_time_to and last_open >= options.end_time_to: continue  # fmt: skip # noqa: E701
                requests.append(
                    dict(
                        row,
                        window_start_time=start,
                        window_end_time=last_open + timedelta(microseconds=1),
                        window_size=candidate.window_size,
                        interval_code=candidate.interval.value,
                    )
                )
    return requests


def counterpart_windows(connection, leaders, feature, options):
    seen = {
        (c.listing.listing_id, c.interval.value, c.window_size, c.start_time)
        for c in leaders
    }
    requests = []
    for row in (
        *_related_listing_requests(connection, leaders, options),
        *_shared_time_requests(connection, leaders, options),
    ):
        key = (
            _row_to_listing(row).listing_id,
            row["interval_code"],
            row["window_size"],
            row["window_start_time"],
        )
        if key in seen: continue  # fmt: skip # noqa: E701
        seen.add(key)
        requests.append(row)
    return verified_price_candidates(
        read_distinct_windows(connection, requests), options, feature
    )


def related_price_ranges(connection, candidates, interval, options):
    if not candidates: return []  # fmt: skip # noqa: E701
    listings = [
        row
        for row in history_ranges(connection, options, [interval.value])
        if (row.get("exchange") or "").upper() == "BINANCE"
        and row.get("market_type") in ("SPOT", "USD_M_FUTURES")
        and (row.get("asset_class") or "").lower() == "crypto"
        and is_supported_short_interval_market(
            interval=interval,
            exchange=row["exchange"],
            symbol=row["symbol"],
            market_type=row["market_type"],
        )
    ]
    if not listings: return []  # fmt: skip # noqa: E701
    by_symbol = defaultdict(list)
    for row in listings: by_symbol[shape_symbol(row["symbol"], row["exchange"])].append(row)  # fmt: skip # noqa: E701
    columns = options.channel_pattern.columns
    step = interval_duration(interval)

    @cache
    def measures(size): return tuple(prepare_channel_rms(q, size) for q in columns)  # fmt: skip

    def error(c):
        remaining_timeout_seconds(1.0)
        if len(columns) == 4:
            prices = chart_price_channels(c.candles)
        else:
            feature = c.persisted_feature or build_candle_window_feature(
                c.candles, c.window_size
            )
            prices = (feature.vector[::4],)
        return sum(
            measure(col) ** 2
            for measure, col in zip(measures(c.window_size), prices, strict=True)
        )

    siblings_left, contemporary_left = _MAX_SIBLING_BARS, _MAX_CONTEMPORARY_BARS
    seen = set()
    times = []
    times_checked = 0
    rows = []

    def propose(row, candidate):
        key = row["market_symbol_id"], candidate.start_time, candidate.window_size
        if key in seen: return 0  # fmt: skip # noqa: E701
        seen.add(key)
        rows.append(
            dict(
                row,
                interval_code=interval.value,
                window_start_time=candidate.start_time,
                window_size=candidate.window_size,
            )
        )
        return candidate.window_size + 2 * _RADIUS

    eligible = (
        c
        for c in candidates
        if c.interval == interval
        and (c.listing.exchange or "").upper() == "BINANCE"
        and c.listing.asset_class.lower() == "crypto"
    )
    for c in sorted(eligible, key=error):
        remaining_timeout_seconds(1.0)
        size, start = c.window_size, c.start_time
        cost = size + 2 * _RADIUS

        latest_start = start + _RADIUS * step
        earliest_last_bar = start + (size - 1 - _RADIUS) * step

        for sibling in by_symbol[shape_symbol(c.symbol, c.listing.exchange)]:
            if siblings_left >= cost and sibling["listing_id"] != c.listing.listing_id and _covers(sibling, latest_start, earliest_last_bar): siblings_left -= propose(sibling, c)  # fmt: skip # noqa: E701
        if contemporary_left < cost or len(times) >= _MAX_DISTINCT_TIMES or times_checked >= 4 * _MAX_DISTINCT_TIMES: continue  # fmt: skip # noqa: E701
        if any(abs(start - t) <= step * max(6, min(size, n) // 2) for t, n in times): continue  # fmt: skip # noqa: E701
        times_checked += 1
        at_time = [
            row for row in listings if _covers(row, latest_start, earliest_last_bar)
        ]
        if len(at_time) * cost > contemporary_left: continue  # fmt: skip # noqa: E701
        times.append((start, size))
        for row in at_time: contemporary_left -= propose(row, c)  # fmt: skip # noqa: E701
    return indexed_price_ranges(rows, _RADIUS, options)
