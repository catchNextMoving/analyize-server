import logging
from dataclasses import replace
from typing import Any

from app.adapters.postgres import PostgresConnectionFactory
from app.candle_features.models import (
    WINDOW_STRIDES,
    WindowFeature,
)
from app.core.deadline import current_request_id, remaining_timeout_seconds
from app.market_data.intervals import interval_duration
from app.shared.enums import CandleInterval
from app.similarity_search.adapters.postgres_filters import (
    _price_feature_table_name,
)
from app.similarity_search.adapters.postgres_fusion import fuse_rows
from app.similarity_search.adapters.postgres_rows import (
    _fetch_candidate_candles_batch,
    _is_complete_candidate_window,
    _row_to_candidate,
)
from app.similarity_search.adapters.postgres_v2_query import _v2_sidecar_query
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
)

logger = logging.getLogger(__name__)


class PostgresV2CandidateSearchRepository:
    def __init__(
        self,
        connection_factory: PostgresConnectionFactory,
        *,
        retrieval_mode: str = "ann",
        hnsw_ef_search: int | None = None,
        hnsw_max_scan_tuples: int = 20000,
    ) -> None:
        self.connection_factory = connection_factory
        if retrieval_mode not in {"ann", "exact"}: raise ValueError("retrieval_mode must be ann or exact")  # fmt: skip # noqa: E701
        self.retrieval_mode = retrieval_mode
        self.hnsw_ef_search = hnsw_ef_search
        self.hnsw_max_scan_tuples = hnsw_max_scan_tuples

    def search(
        self,
        query_feature: WindowFeature,
        interval: CandleInterval,
        options: SearchOptions,
    ) -> list[CandidateSegment]:
        intervals = options.candidate_intervals or (interval,)
        targets = retrieval_targets(query_feature, intervals)
        if not targets: return []  # fmt: skip # noqa: E701
        per_lane_limit = lane_row_budget(options.candidate_pool_size, len(targets) * 2)

        def read(connection: Any) -> list[CandidateSegment]:
            if self.retrieval_mode == "ann" and self.hnsw_ef_search is not None:
                connection.execute(
                    "select set_config('hnsw.ef_search', %s, true), "
                    "set_config('hnsw.iterative_scan', 'strict_order', true), "
                    "set_config('hnsw.max_scan_tuples', %s, true)",
                    (str(self.hnsw_ef_search), str(self.hnsw_max_scan_tuples)),
                )
            lanes: list[list[dict[str, Any]]] = []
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
                    sql, params = _v2_sidecar_query(
                        window_size,
                        vector,
                        interval,
                        effective_options,
                        per_lane_limit,
                        channel=channel,
                        exact=self.retrieval_mode == "exact",
                    )
                    try: lanes.append(connection.execute(sql, params).fetchall())  # fmt: skip # noqa: E701
                    except Exception as exc:
                        if getattr(exc, "sqlstate", None) in {"42P01", "42703"}:
                            raise SearchIndexNotReadyError(
                                f"V2 sidecar {_price_feature_table_name(window_size)} is not ready"
                            ) from exc
                        raise

            rows = fuse_rows(
                lanes,
                options.candidate_pool_size * RETRIEVAL_OVERFETCH,
            )
            halo_rows = []
            for row in rows:
                step = interval_duration(CandleInterval(row["interval_code"]))
                radius = WINDOW_STRIDES[row["window_size"]] // 2
                halo_rows.append(
                    {
                        **row,
                        "window_start_time": row["window_start_time"] - radius * step,
                        "window_end_time": row["window_end_time"] + radius * step,
                    }
                )
            halos = _fetch_candidate_candles_batch(
                connection, halo_rows, completed_only=True
            )
            candidates: list[CandidateSegment] = []
            seen = set()
            incomplete_candidate_count = 0
            for row, halo in zip(rows, halos, strict=True):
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
                for candidate in refined_candidates(seed, halo, query_feature, options):
                    key = (
                        candidate.listing.listing_id,
                        candidate.interval,
                        candidate.start_time,
                        candidate.window_size,
                    )
                    if key in seen: continue  # fmt: skip # noqa: E701
                    seen.add(key)
                    candidates.append(candidate)
                    if len(candidates) >= options.candidate_pool_size: return candidates  # fmt: skip # noqa: E701
            if incomplete_candidate_count:
                logger.warning(
                    "incomplete candidate candle windows excluded",
                    extra={
                        "request_id": current_request_id(),
                        "failure_stage": "candidate_candle_retrieval",
                        "excluded_candidate_count": incomplete_candidate_count,
                    },
                )
            return candidates

        return self.connection_factory.run_read(
            read, operation_name="candidate_search_v2"
        )
