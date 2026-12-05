from app.candle_features.encoding import build_candle_window_feature
from app.candle_features.models import WindowFeature
from app.market_data.models import Candle
from app.shared.enums import QuerySourceType
from app.shared.numeric import clamp
from app.similarity_search.models import CandidateSegment
from app.similarity_search.ranking_models import (
    RankedCandidate,
    RankingDataError,
    RankingWeights,
    SimilarityScores,
)
from app.similarity_search.scoring_v2 import score_components, validate_alignment_policy


class V2RankingStrategy:
    def __init__(
        self, *, dtw_band_fraction: float = 0.1, dtw_warp_penalty: float = 0.05
    ) -> None:
        validate_alignment_policy(dtw_band_fraction, dtw_warp_penalty)
        self.dtw_band_fraction = dtw_band_fraction
        self.dtw_warp_penalty = dtw_warp_penalty

    def score(
        self,
        query_candles: list[Candle],
        candidate: CandidateSegment,
        weights: RankingWeights,
        query_source: QuerySourceType,
        query_feature: WindowFeature | None,
    ) -> RankedCandidate:
        query_feature = query_feature or build_candle_window_feature(
            query_candles, window_size=candidate.window_size
        )
        candidate_feature = candidate.persisted_feature or build_candle_window_feature(
            candidate.candles, window_size=candidate.window_size
        )
        if query_feature.feature_version != candidate_feature.feature_version:
            raise RankingDataError("query and candidate feature versions must match")
        components, active = score_components(
            query_feature,
            candidate_feature,
            query_candles,
            candidate.candles,
            query_source,
            band_fraction=self.dtw_band_fraction,
            warp_penalty=self.dtw_warp_penalty,
            volume_price_share=weights.volume_price_share,
        )
        total_weight = sum(getattr(weights, name) for name in active)
        final_score = (
            sum(components[name] * getattr(weights, name) for name in active)
            / total_weight
            if total_weight
            else 0.0
        )
        scores = SimilarityScores(
            total=round(clamp(final_score, 0.0, 1.0), 6),
            **{name: round(value, 6) for name, value in components.items()},
        )
        return RankedCandidate(
            candidate=candidate,
            rank=1,
            distance=round(1.0 - final_score, 9),
            score=scores.total,
            scores=scores,
            query_source=query_source,
        )

    def sort_key(self, result: RankedCandidate) -> tuple[float, float, str]:
        return -result.score, result.distance, result.candidate.candidate_id
