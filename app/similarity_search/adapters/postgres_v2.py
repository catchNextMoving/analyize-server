import logging
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from typing import Any

from app.adapters.postgres import PostgresConnectionFactory
from app.candle_features.models import (
    WINDOW_STRIDES,
    WindowFeature,
)
from app.core.deadline import current_request_id, remaining_timeout_seconds
from app.market_data.intervals import interval_duration
from app.shared.enums import CandleInterval
from app.similarity_search.adapters.postgres_bounded_windows import (
    bounded_listing_scope,
    native_windows,
)
from app.similarity_search.adapters.postgres_channel_windows import (
    channel_scope,
    channel_windows,
    indexed_channel_radius,
    indexed_channel_windows,
)
from app.similarity_search.adapters.postgres_filters import (
    _price_feature_table_name,
)
from app.similarity_search.adapters.postgres_fusion import fuse_rows, row_identity
from app.similarity_search.adapters.postgres_minute_bounds import (
    minute_bound_listings,
    minute_window_pool,
)
from app.similarity_search.adapters.postgres_price_history import (
    certify_price_history,
    supports_history_search,
)
from app.similarity_search.adapters.postgres_projected_windows import (
    indexed_price_ranges,
    merge_indexed_price_ranges,
    projected_channel_windows,
    projected_price_candidates,
)
from app.similarity_search.adapters.postgres_related_windows import (
    counterpart_windows,
    related_price_ranges,
)
from app.similarity_search.adapters.postgres_rows import (
    _is_complete_candidate_window,
    _iter_completed_candidate_candles,
    _row_to_candidate,
)
from app.similarity_search.adapters.postgres_v2_query import _v2_sidecar_query
from app.similarity_search.adapters.postgres_window_index import (
    finish_native_nominations,
    start_native_nominations,
    supports_native_nominations,
    window_index_candidates,
)
from app.similarity_search.bounded_ranking import BoundedWindowPool
from app.similarity_search.models import CandidateSegment, SearchOptions
from app.similarity_search.ports import (
    SearchIndexNotReadyError,
)
from app.similarity_search.retrieval_policy import (
    RETRIEVAL_OVERFETCH,
    lane_row_budget,
    refined_candidates,
    resampled_query,
    retrieval_targets,
    select_indexed_candidates,
    shifted_price_vectors,
)

logger = logging.getLogger(__name__)


def _market_price_ranges(query_feature, targets, options, fetch_lane):
    # In an all-history ANN search one market can occupy both shared lanes.
    # Reserve seeds per Binance market, then score the original native shapes.
    markets = ("SPOT", "USD_M_FUTURES")
    if options.start_time_from is not None or (options.market_types and not set(markets).issubset(options.market_types)): return []  # fmt: skip # noqa: E701
    radius = 3
    bars_per_rank = sum(4 * (size + 2 * radius) for size, _ in targets)
    limit = min(100, 49_152 // bars_per_rank)
    if not limit: return []  # fmt: skip # noqa: E701
    rows = []
    for size, group in targets:
        query = resampled_query(query_feature, size)
        for market in markets:
            effective = replace(
                options, market_types=(market,), candidate_intervals=group
            )
            for channel, values in (
                ("price", query.vector[::4]),
                ("structure", query.vector),
            ):
                rows.extend(fetch_lane(size, effective, channel, values, limit=limit))
    return indexed_price_ranges(rows, radius, options)


class PostgresV2CandidateSearchRepository:
    def __init__(
        self,
        connection_factory: PostgresConnectionFactory,
        *,
        retrieval_mode: str = "ann",
        window_index_root: str | Path | None = None,
        hnsw_ef_search: int | None = None,
        hnsw_max_scan_tuples: int = 20000,
    ) -> None:
        self.connection_factory = connection_factory
        if retrieval_mode not in {"ann", "exact"}: raise ValueError("retrieval_mode must be ann or exact")  # fmt: skip # noqa: E701
        self.retrieval_mode = retrieval_mode
        self.window_index_root = Path(window_index_root) if window_index_root else None
        self.hnsw_ef_search = hnsw_ef_search
        self.hnsw_max_scan_tuples = hnsw_max_scan_tuples

    def _read_lane(
        self,
        connection,
        window_size,
        vector,
        interval,
        effective_options,
        limit,
        channel,
        readiness_only,
    ):
        sql, params = _v2_sidecar_query(
            window_size,
            vector,
            interval,
            effective_options,
            limit,
            channel=channel,
            exact=self.retrieval_mode == "exact",
        )
        # Resolve the same index contract without scanning ANN on an exhaustive request.
        if readiness_only: sql = f'select * from ({sql}) ready limit 0'  # fmt: skip # noqa: E701
        try: return connection.execute(sql, params).fetchall()  # fmt: skip # noqa: E701
        except Exception as exc:
            if getattr(exc, "sqlstate", None) in {"42P01", "42703"}:
                raise SearchIndexNotReadyError(
                    f"V2 sidecar {_price_feature_table_name(window_size)} is not ready"
                ) from exc
            raise

    def search_price_history(
        self, feature, interval, options, alignment, score, minimum_score=0.0
    ):
        if self.retrieval_mode != "ann" or not supports_history_search(options): return None  # fmt: skip # noqa: E701
        # Leave time for live verification of the bar index when the historical scan is incomplete.
        indexed_single_interval = len(
            options.candidate_intervals
        ) == 1 and supports_native_nominations(self.window_index_root, options)
        reserve_seconds = 38 if indexed_single_interval else 15
        if remaining_timeout_seconds(reserve_seconds)<reserve_seconds: return None  # fmt: skip # noqa: E701

        def check_ready(db, sizes):
            for size in sizes:
                query = resampled_query(feature, size)
                for channel, vector in (
                    ("price", query.vector[::4]),
                    ("structure", query.vector),
                ):
                    self._read_lane(
                        db, size, vector, interval, options, 1, channel, True
                    )

        return self.connection_factory.run_read(
            lambda db: certify_price_history(
                db,
                feature,
                interval,
                options,
                alignment,
                score,
                check_ready,
                minimum_score,
                reserve_seconds=reserve_seconds,
                indexed_single_interval=indexed_single_interval,
            ),
            operation_name="candidate_price_history",
        )

    def counterpart_windows(self, selected, feature, options):
        if self.retrieval_mode != "ann" or not options.channel_pattern or options.channel_pattern.channel not in ("weighted", "chart_price"): return []  # fmt: skip # noqa: E701
        if options.market_types and {"SPOT", "USD_M_FUTURES"}.isdisjoint(options.market_types): return []  # fmt: skip # noqa: E701
        leaders = [
            c
            for c in selected
            if c.listing.exchange == "BINANCE"
            and c.listing.asset_class == "crypto"
            and c.market_type in ("SPOT", "USD_M_FUTURES")
        ]
        if not leaders: return []  # fmt: skip # noqa: E701
        return self.connection_factory.run_read(
            lambda db: counterpart_windows(db, leaders, feature, options),
            operation_name="candidate_market_counterparts",
        )

    def search(
        self,
        query_feature: WindowFeature,
        interval: CandleInterval,
        options: SearchOptions,
    ) -> list[CandidateSegment]:
        return self._search(query_feature, interval, options, alignment=None)

    def search_for_ranking(
        self, query_feature, interval, options, alignment
    ) -> list[CandidateSegment] | BoundedWindowPool:
        return self._search(query_feature, interval, options, alignment=alignment)

    def _search(self, query_feature, interval, options, *, alignment):
        intervals = options.candidate_intervals or (interval,)
        targets = retrieval_targets(query_feature, intervals, options)
        if not targets: return []  # fmt: skip # noqa: E701
        per_lane_limit = lane_row_budget(options.candidate_pool_size, len(targets) * 2)

        def gather(connection: Any, stack):
            minute_listings = (
                minute_bound_listings(connection, targets, options, query_feature)
                if alignment is not None
                else None
            )
            bounded_listings = (
                minute_listings
                if minute_listings is not None
                else bounded_listing_scope(connection, targets, options)
            )
            weighted_only = (
                options.channel_pattern is not None
                and options.channel_pattern.channel == "weighted"
            )
            channel_listings = (
                channel_scope(connection, targets, options)
                if bounded_listings is None
                and (
                    not weighted_only
                    or len(options.channel_pattern.columns[0])
                    == query_feature.window_size
                )
                else None
            )
            if (
                bounded_listings is None
                and self.retrieval_mode == "ann"
                and self.hnsw_ef_search is not None
            ):
                connection.execute(
                    "select set_config('hnsw.ef_search', %s, true), "
                    "set_config('hnsw.iterative_scan', 'strict_order', true), "
                    "set_config('hnsw.max_scan_tuples', %s, true)",
                    (str(self.hnsw_ef_search), str(self.hnsw_max_scan_tuples)),
                )

            def fetch_lane(
                window_size,
                effective_options,
                channel,
                vector,
                *,
                readiness_only=False,
                limit=per_lane_limit,
            ):
                return self._read_lane(
                    connection,
                    window_size,
                    vector,
                    interval,
                    effective_options,
                    limit,
                    channel,
                    bounded_listings is not None or readiness_only,
                )

            price_pattern = (
                options.channel_pattern is not None
                and options.channel_pattern.channel == "chart_price"
            )
            if channel_listings is not None and not (price_pattern or weighted_only):
                for size, group in targets:
                    # Both tables and embeddings form the V2 readiness contract.
                    effective = replace(options, candidate_intervals=group)
                    sample = resampled_query(query_feature, size)
                    fetch_lane(
                        size,
                        effective,
                        "price",
                        sample.vector[::4],
                        readiness_only=True,
                    )
                    fetch_lane(
                        size, effective, "structure", sample.vector, readiness_only=True
                    )
                scan = (
                    projected_channel_windows
                    if channel_listings.projected
                    else channel_windows
                )
                selected = scan(
                    connection, channel_listings.requests, options, query_feature
                )
                if selected is not None: return selected  # fmt: skip # noqa: E701

            native = None
            if (
                alignment is not None
                and self.retrieval_mode == "ann"
                and bounded_listings is None
                and channel_listings is None
            ):
                native = start_native_nominations(
                    connection, self.window_index_root, query_feature, targets, options
                )
                if native: stack.callback(native.close)  # fmt: skip # noqa: E701
            deferred_shifts = []
            lanes: list[list[dict[str, Any]]] = []
            shifted_lanes: list[list[dict[str, Any]]] = []
            for window_size, target_intervals in targets:
                effective_options = replace(
                    options,
                    candidate_intervals=target_intervals,
                )
                query = resampled_query(query_feature, window_size)
                for channel, vector in (
                    ("price", query.vector[::4]),
                    ("structure", query.vector),
                ):
                    rows = fetch_lane(window_size, effective_options, channel, vector)
                    lanes.append(rows)
                    if (
                        channel == "price"
                        and bounded_listings is None
                        and len(rows) == per_lane_limit
                    ):
                        for prices in shifted_price_vectors(query):
                            lane = (window_size, effective_options, channel, prices)
                            if native: deferred_shifts.append(lane)  # fmt: skip # noqa: E701
                            else: shifted_lanes.append(fetch_lane(*lane))  # fmt: skip # noqa: E701

            native_candidates = (
                finish_native_nominations(
                    connection, native, query_feature, options, alignment
                )
                if native
                else None
            )
            complete_native = native_candidates is not None and native.complete
            if not complete_native: shifted_lanes.extend(fetch_lane(*lane) for lane in deferred_shifts)  # fmt: skip # noqa: E701
            if minute_listings is not None: return minute_window_pool(connection, minute_listings, targets, options, query_feature, alignment)  # fmt: skip # noqa: E701
            if bounded_listings is not None:
                return native_windows(
                    connection, bounded_listings, targets, options, query_feature
                )
            rows = fuse_rows(
                lanes,
                options.candidate_pool_size * RETRIEVAL_OVERFETCH,
            )
            primary_count = len(rows)
            primary_keys = {row_identity(row) for row in rows}
            rows.extend(
                row
                for row in fuse_rows(
                    shifted_lanes, options.candidate_pool_size * RETRIEVAL_OVERFETCH
                )
                if row_identity(row) not in primary_keys
            )
            seed_radius = (
                None
                if weighted_only
                else indexed_channel_radius(rows, options.channel_pattern)
            )
            channel_radius = None if price_pattern else seed_radius
            halo_rows = []
            for row in rows:
                step = interval_duration(CandleInterval(row["interval_code"]))
                # The close-only pass and the full-score pass can each move half a stride.
                radius = (
                    channel_radius
                    if channel_radius is not None
                    else WINDOW_STRIDES[row["window_size"]]
                )
                start = row["window_start_time"] - radius * step
                end = row["window_end_time"] + radius * step
                if channel_radius is not None and options.start_time_from is not None: start = max(start, options.start_time_from)  # fmt: skip # noqa: E701
                if channel_radius is not None and options.end_time_to is not None: end = min(end, options.end_time_to)  # fmt: skip # noqa: E701
                halo_rows.append(
                    {
                        **row,
                        "window_start_time": start,
                        "window_end_time": end,
                    }
                )
            halos = _iter_completed_candidate_candles(connection, halo_rows)
            if channel_radius is not None:
                cached = list(halos)
                selected = indexed_channel_windows(rows, cached, options, query_feature)
                if selected is not None: return selected  # fmt: skip # noqa: E701
                halos = iter(cached)
            candidates: list[CandidateSegment] = []
            shifted_candidates: list[CandidateSegment] = []
            seen = set()
            incomplete_candidate_count = 0
            for index, (row, halo) in enumerate(zip(rows, halos, strict=True)):
                remaining_timeout_seconds(1.0)
                candles = [
                    candle
                    for candle in halo
                    if row["window_start_time"]
                    <= candle.open_time
                    < row["window_end_time"]
                ]
                if not _is_complete_candidate_window(row, candles):
                    incomplete_candidate_count += 1
                    continue
                seed = _row_to_candidate(row, candles)
                destination = (
                    candidates if index < primary_count else shifted_candidates
                )
                for candidate in refined_candidates(seed, halo, query_feature, options):
                    key = (
                        candidate.listing.listing_id,
                        candidate.interval,
                        candidate.start_time,
                        candidate.window_size,
                    )
                    if key in seen: continue  # fmt: skip # noqa: E701
                    seen.add(key)
                    destination.append(candidate)
            if incomplete_candidate_count:
                logger.warning(
                    "incomplete candidate candle windows excluded",
                    extra={
                        "request_id": current_request_id(),
                        "failure_stage": "candidate_candle_retrieval",
                        "excluded_candidate_count": incomplete_candidate_count,
                    },
                )
            selected = select_indexed_candidates(
                candidates, shifted_candidates, options
            )
            if not (price_pattern or weighted_only): return selected  # fmt: skip # noqa: E701

            def identity(c): return c.listing.listing_id, c.interval, c.window_size, c.start_time  # fmt: skip # noqa: E701

            existing = {identity(c) for c in selected}

            def add_candidates(extra):
                for c in extra:
                    key = identity(c)
                    if key in existing: continue  # fmt: skip # noqa: E701
                    existing.add(key)
                    selected.append(c)

            if native_candidates is not None:
                add_candidates(native_candidates)
                # An interrupted scan only covered a prefix of its market groups.
                if complete_native: return selected  # fmt: skip # noqa: E701
            if weighted_only and channel_listings is not None:
                add_candidates(
                    projected_price_candidates(
                        connection, channel_listings.requests, options, query_feature
                    )
                )
            if price_pattern:
                requests = (
                    channel_listings.requests
                    if channel_listings is not None
                    else indexed_price_ranges(rows, seed_radius, options)
                )
                broad = (
                    channel_listings is None
                    and options.start_time_from is None
                    and self.retrieval_mode == "ann"
                    and any(
                        (row.get("exchange") or "").upper() == "BINANCE"
                        and row.get("market_type") in ("SPOT", "USD_M_FUTURES")
                        for row in rows
                    )
                )
                if broad:
                    market_targets = [
                        (size, (interval,))
                        for size, group in targets
                        if interval in group
                    ]
                    if market_targets:
                        market_requests = _market_price_ranges(
                            query_feature, market_targets, options, fetch_lane
                        )
                        if market_requests: requests = merge_indexed_price_ranges([*requests, *market_requests])  # fmt: skip # noqa: E701

                def add_projections(ranges):
                    if ranges: add_candidates(projected_price_candidates(connection, ranges, options, query_feature))  # fmt: skip # noqa: E701

                add_projections(requests)
                if broad and len(intervals) == 1:
                    add_projections(
                        related_price_ranges(
                            connection, selected, intervals[0], options
                        )
                    )
            if (
                self.window_index_root
                and self.retrieval_mode == "ann"
                and channel_listings is None
                and options.channel_pattern.weights
            ):
                add_candidates(
                    window_index_candidates(
                        connection,
                        self.window_index_root,
                        query_feature,
                        targets,
                        options,
                        alignment=alignment,
                    )
                )
            return selected

        def read(connection):
            with ExitStack() as stack: return gather(connection,stack)  # fmt: skip # noqa: E701

        return self.connection_factory.run_read(
            read, operation_name="candidate_search_v2"
        )
