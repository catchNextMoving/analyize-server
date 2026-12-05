from dataclasses import replace
from itertools import zip_longest

from app.candle_features.encoding import build_candle_window_feature
from app.candle_features.models import WindowFeature
from app.shared.enums import CandleInterval
from app.similarity_search.adapters.memory_candidates import build_fixture_candidate
from app.similarity_search.candidate_policy import passes_candidate_filters
from app.similarity_search.models import CandidateSegment, SearchOptions
from app.similarity_search.retrieval_policy import (
    candle_metadata,
    price_distance,
    resampled_query,
    retrieval_targets,
)
from app.similarity_search.similarity import l2_distance


class InMemoryV2CandidateSearchRepository:
    """Deterministic V2 development candidates."""

    def search(
        self,
        query_feature: WindowFeature,
        interval: CandleInterval,
        options: SearchOptions,
    ) -> list[CandidateSegment]:
        lanes = []
        intervals = options.candidate_intervals or (interval,)
        for size, target_intervals in retrieval_targets(
            query_feature, intervals, options
        ):
            query = resampled_query(query_feature, size)
            price_lane = []
            structure_lane = []
            for candidate_interval in target_intervals:
                for candidate_id, symbol, drift, wave in (
                    ("fixture-btc-2024-01", "BTCUSDT", 0.95, 0.7),
                    ("fixture-eth-2024-03", "ETHUSDT", 0.75, 1.2),
                    ("fixture-btc-2023-11", "BTCUSDT", -0.15, 1.8),
                ):
                    candidate = build_fixture_candidate(
                        candidate_id, symbol, candidate_interval, size, drift, wave
                    )
                    feature = build_candle_window_feature(
                        candidate.candles, window_size=size
                    )
                    candidate = replace(
                        candidate,
                        candidate_id=f"{candidate_id}:{candidate_interval.value}:{size}",
                        end_time=candidate.candles[-1].close_time,
                        vector_distance=price_distance(query, feature),
                        **candle_metadata(candidate.candles),
                    )
                    if not passes_candidate_filters(candidate, options): continue  # fmt: skip # noqa: E701
                    price_lane.append((candidate.vector_distance, candidate))
                    structure_lane.append(
                        (l2_distance(query.vector, feature.vector), candidate)
                    )
            for lane in (price_lane, structure_lane):
                lanes.append(
                    [
                        candidate
                        for _, candidate in sorted(
                            lane,
                            key=lambda item: (
                                item[0],
                                item[1].interval != interval,
                                item[1].candidate_id,
                            ),
                        )
                    ]
                )
        candidates = []
        seen = set()
        for rank_candidates in zip_longest(*lanes):
            for candidate in rank_candidates:
                if candidate is None or candidate.candidate_id in seen: continue  # fmt: skip # noqa: E701
                seen.add(candidate.candidate_id)
                candidates.append(candidate)
                if len(candidates) >= options.candidate_pool_size: return candidates  # fmt: skip # noqa: E701
        return candidates
