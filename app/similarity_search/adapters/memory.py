from dataclasses import replace
from datetime import datetime, timedelta, timezone
from itertools import zip_longest
from statistics import mean

from app.market_data.adapters.memory_candles import build_fixture_candles
from app.market_data.intervals import interval_duration
from app.market_data.listings import candidate_listing_from_market
from app.market_data.models import Candle
from app.patterns.encoding import build_candle_window_feature
from app.patterns.models import WindowFeature
from app.shared.enums import CandleInterval, SearchProfile
from app.shared.numeric import linear_slope
from app.similarity_search.candidate_policy import passes_candidate_filters
from app.similarity_search.models import CandidateSegment, SearchOptions
from app.similarity_search.retrieval_policy import (
    candle_metadata,
    price_distance,
    resampled_query,
    retrieval_targets,
)
from app.similarity_search.similarity import l2_distance


class InMemoryCandidateSearchRepository:
    """Development adapter that mirrors the future pgvector repository contract."""

    def __init__(self, *, pipeline_version: str = "v1") -> None:
        self.pipeline_version = pipeline_version

    def search(
        self,
        query_feature: WindowFeature,
        interval: CandleInterval,
        options: SearchOptions,
    ) -> list[CandidateSegment]:
        if self.pipeline_version == "v2":
            return self._search_v2(query_feature, interval, options)
        options = replace(options, query_window_exclusion=None)
        candidate_intervals = options.candidate_intervals or (interval,)
        candidates = []
        for candidate_interval in candidate_intervals:
            candidates.extend(
                [
                    self._candidate(
                        "fixture-btc-2024-01",
                        "BTCUSDT",
                        candidate_interval,
                        query_feature.window_size,
                        0.95,
                        0.7,
                    ),
                    self._candidate(
                        "fixture-eth-2024-03",
                        "ETHUSDT",
                        candidate_interval,
                        query_feature.window_size,
                        0.75,
                        1.2,
                    ),
                    self._candidate(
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
            self._with_distance(candidate, query_feature) for candidate in candidates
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

    def _search_v2(
        self,
        query_feature: WindowFeature,
        interval: CandleInterval,
        options: SearchOptions,
    ) -> list[CandidateSegment]:
        lanes = []
        intervals = options.candidate_intervals or (interval,)
        for size, target_intervals in retrieval_targets(query_feature, intervals):
            query = resampled_query(query_feature, size)
            price_lane = []
            structure_lane = []
            for candidate_interval in target_intervals:
                for candidate_id, symbol, drift, wave in (
                    ("fixture-btc-2024-01", "BTCUSDT", 0.95, 0.7),
                    ("fixture-eth-2024-03", "ETHUSDT", 0.75, 1.2),
                    ("fixture-btc-2023-11", "BTCUSDT", -0.15, 1.8),
                ):
                    candidate = self._candidate(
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
                    if not passes_candidate_filters(candidate, options):
                        continue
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
                if candidate is None or candidate.candidate_id in seen:
                    continue
                seen.add(candidate.candidate_id)
                candidates.append(candidate)
                if len(candidates) >= options.candidate_pool_size:
                    return candidates
        return candidates

    def _candidate(
        self,
        candidate_id: str,
        symbol: str,
        interval: CandleInterval,
        window_size: int,
        drift: float,
        wave: float,
    ) -> CandidateSegment:
        candles = build_fixture_candles(
            symbol=symbol,
            interval=interval,
            start_time=(
                datetime(2023, 1, 1, tzinfo=timezone.utc)
                + timedelta(days=len(candidate_id))
            ),
            step=interval_duration(interval),
            count=window_size,
            drift=drift,
            wave=wave,
        )
        return CandidateSegment(
            candidate_id=candidate_id,
            listing=candidate_listing_from_market(
                symbol=symbol,
                exchange="BINANCE",
                market_type="USD_M_FUTURES",
            ),
            interval=interval,
            search_profile=SearchProfile.FIXED_WINDOW,
            window_size=window_size,
            start_time=candles[0].open_time,
            end_time=candles[-1].close_time,
            vector_distance=0.0,
            candles=candles,
            **_quote_volume_metadata(candles),
        )

    def _with_distance(
        self,
        candidate: CandidateSegment,
        query_feature: WindowFeature,
    ) -> CandidateSegment:
        feature = build_candle_window_feature(
            candidate.candles, window_size=query_feature.window_size
        )
        return replace(
            candidate,
            vector_distance=l2_distance(query_feature.vector, feature.vector),
        )


def _quote_volume_metadata(candles: list[Candle]) -> dict[str, float | None]:
    quote_volumes = [
        float(candle.quote_volume)
        for candle in candles
        if candle.quote_volume is not None
    ]
    if len(quote_volumes) != len(candles) or not quote_volumes:
        return {
            "avg_quote_volume": None,
            "max_quote_volume": None,
            "total_quote_volume": None,
            "volume_spike_ratio": None,
            "volume_trend_slope": None,
        }
    avg_quote_volume = mean(quote_volumes)
    return {
        "avg_quote_volume": float(avg_quote_volume),
        "max_quote_volume": float(max(quote_volumes)),
        "total_quote_volume": float(sum(quote_volumes)),
        "volume_spike_ratio": (
            float(max(quote_volumes) / avg_quote_volume)
            if avg_quote_volume > 0
            else 0.0
        ),
        "volume_trend_slope": float(linear_slope(quote_volumes)),
    }
