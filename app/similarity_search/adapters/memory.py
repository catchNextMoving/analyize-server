from dataclasses import replace

from app.candle_features.models import WindowFeature
from app.shared.enums import CandleInterval
from app.similarity_search.adapters.memory_candidates import (
    _with_distance,
    build_fixture_candidate,
)
from app.similarity_search.candidate_policy import passes_candidate_filters
from app.similarity_search.models import CandidateSegment, SearchOptions


class InMemoryCandidateSearchRepository:
    """Deterministic V1 development candidates."""

    def search(
        self,
        query_feature: WindowFeature,
        interval: CandleInterval,
        options: SearchOptions,
    ) -> list[CandidateSegment]:
        options = replace(options, query_window_exclusion=None)
        candidate_intervals = options.candidate_intervals or (interval,)
        candidates = []
        for candidate_interval in candidate_intervals:
            candidates.extend(
                [
                    build_fixture_candidate(
                        "fixture-btc-2024-01",
                        "BTCUSDT",
                        candidate_interval,
                        query_feature.window_size,
                        0.95,
                        0.7,
                    ),
                    build_fixture_candidate(
                        "fixture-eth-2024-03",
                        "ETHUSDT",
                        candidate_interval,
                        query_feature.window_size,
                        0.75,
                        1.2,
                    ),
                    build_fixture_candidate(
                        "fixture-btc-2023-11",
                        "BTCUSDT",
                        candidate_interval,
                        query_feature.window_size,
                        -0.15,
                        1.8,
                    ),
                ]
            )
        scored_candidates = [
            _with_distance(candidate, query_feature) for candidate in candidates
        ]
        filtered = [
            candidate
            for candidate in scored_candidates
            if passes_candidate_filters(candidate, options)
        ]
        return sorted(
            filtered,
            key=lambda candidate: (
                candidate.vector_distance,
                candidate.interval != interval,
                candidate.candidate_id,
                candidate.interval.value,
            ),
        )[: options.candidate_pool_size]
