import logging
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from functools import cache
from math import isclose, log
from statistics import pstdev

from app.candle_features.encoding import normalize_price_levels
from app.candle_features.models import WindowFeature
from app.contracts.search import WarningMessage
from app.core.deadline import SearchDeadlineExceeded, current_request_id
from app.core.monitoring import current_monitoring, measure_stage
from app.market_data.models import Candle
from app.shared.enums import CandleInterval, QuerySourceType, SearchStatus, WarningCode
from app.shared.external_io import (
    RepositoryError,
    RepositoryInvalidResponse,
    RepositoryTimeout,
    RepositoryUnavailable,
)
from app.similarity_search.bounded_ranking import BoundedWindowPool
from app.similarity_search.engine_registry import (
    SearchEngineNotRegisteredError,
    SearchEngineRegistry,
    SearchEngineRuntime,
)
from app.similarity_search.models import (
    ChannelPattern,
    PartialHistoryCandidates,
    SearchOptions,
)
from app.similarity_search.ports import (
    CandidateSearchRepository,
    FeatureTableNotFoundError,
    SearchIndexNotReadyError,
)
from app.similarity_search.ranking import RankingService
from app.similarity_search.ranking_models import (
    RankedCandidate,
    RankingDataError,
    RankingWeights,
)
from app.similarity_search.scoring_v2 import chart_price_channels, log_quote_volumes
from app.similarity_search.turnover import cumulative_turnover

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SearchExecutionResult:
    status: SearchStatus
    results: list[RankedCandidate] = field(default_factory=list)
    warnings: list[WarningMessage] = field(default_factory=list)
    failure_reason: str | None = None


def _window_identity(candidate): return candidate.listing.listing_id, candidate.interval, candidate.window_size, candidate.start_time  # fmt: skip


def _no_candidates():
    return SearchExecutionResult(
        status=SearchStatus.NOT_FOUND,
        warnings=[
            WarningMessage(
                code=WarningCode.LOW_CANDIDATE_COUNT,
                message="primary candidate search returned no results",
            )
        ],
    )


def _index_not_ready():
    return SearchExecutionResult(
        status=SearchStatus.FAILED,
        warnings=[
            WarningMessage(
                code=WarningCode.CANDIDATE_SEARCH_FAILED,
                message="The search index is not ready for this pipeline version.",
            )
        ],
    )


def _repository_failure(exc):
    reason = None
    if isinstance(exc, RepositoryTimeout): reason = "repository_timeout"  # fmt: skip # noqa: E701
    elif isinstance(exc, RepositoryUnavailable): reason = "repository_unavailable"  # fmt: skip # noqa: E701
    elif isinstance(exc, RepositoryInvalidResponse): reason = "repository_invalid_response"  # fmt: skip # noqa: E701
    logger.warning(
        "candidate repository failed",
        extra={
            "request_id": current_request_id(),
            "failure_stage": "candidate_search",
            "failure_reason": reason,
            "error_type": type(exc).__name__,
        },
    )
    return SearchExecutionResult(
        status=SearchStatus.FAILED,
        failure_reason=reason,
        warnings=[WarningMessage(code=WarningCode.CANDIDATE_SEARCH_FAILED)],
    )


def _single_channel_pattern(
    weights, feature, source, load_candles
) -> ChannelPattern | None:
    db_source = source == QuerySourceType.DB_OHLCV
    if weights.price_shape or weights.candle_shape or (db_source and weights.volatility): return None  # fmt: skip # noqa: E701
    if weights.wick:
        if db_source and weights.volume_pattern: return None  # fmt: skip # noqa: E701
        return ChannelPattern("wick", (feature.vector[2::4], feature.vector[3::4]))
    if source == QuerySourceType.DB_OHLCV:
        candles = load_candles() or ()
        volumes = log_quote_volumes(candles)
        if volumes is not None:
            return ChannelPattern(
                "volume_pattern",
                (tuple(normalize_price_levels(volumes)),),
                turnover_cdf=tuple(
                    cumulative_turnover([bar.quote_volume for bar in candles])
                ),
            )
    return None


def _retrieval_pattern(weights, feature, source, load_candles) -> ChannelPattern | None:
    db_source = source == QuerySourceType.DB_OHLCV
    other_weights = weights.candle_shape + weights.wick
    if db_source: other_weights += weights.volume_pattern + weights.volatility  # fmt: skip # noqa: E701
    dominant_price = weights.price_shape > 0 and (
        weights.price_shape >= other_weights
        or isclose(weights.price_shape, other_weights, rel_tol=1e-15)
    )
    if (
        source == QuerySourceType.IMAGE_EXTRACTED
        and feature.image_price_mask
        and (weights.price_shape or other_weights)
    ):
        return ChannelPattern(
            "weighted",
            feature.image_price_channels,
            weights=weights,
            measured_image=True,
        )
    if not dominant_price:
        single = _single_channel_pattern(weights, feature, source, load_candles)
        if single is not None: return single  # fmt: skip # noqa: E701
        if not (weights.price_shape or weights.candle_shape or weights.wick or (db_source and weights.volatility)): return None  # fmt: skip # noqa: E701
    channel = "chart_price" if dominant_price else "weighted"
    if source == QuerySourceType.IMAGE_EXTRACTED and feature.image_price_channels: return ChannelPattern(channel, feature.image_price_channels, weights=weights, measured_image=True)  # fmt: skip # noqa: E701
    if not db_source: return ChannelPattern(channel, (tuple(feature.vector[::4]),), weights=weights)  # fmt: skip # noqa: E701
    candles = load_candles()
    if not candles: return None  # fmt: skip # noqa: E701
    volumes = log_quote_volumes(candles) if weights.volume_pattern else None
    log_closes = (
        tuple(log(bar.close) for bar in candles) if weights.volatility else None
    )
    return ChannelPattern(
        channel,
        chart_price_channels(candles),
        weights=weights,
        quote_pattern=tuple(normalize_price_levels(volumes))
        if volumes is not None
        else None,
        log_price_std=pstdev(log_closes) if log_closes is not None else None,
        log_close_pattern=log_closes,
        turnover_cdf=tuple(cumulative_turnover([bar.quote_volume for bar in candles]))
        if volumes is not None
        else None,
    )


class SearchExecutionService:
    """Runs the candidate-search and reranking stages for every API flow."""

    def __init__(
        self,
        candidate_search: CandidateSearchRepository,
        ranking_service: RankingService,
        engine_runtimes: dict[str, SearchEngineRuntime] | None = None,
    ) -> None:
        self.registry = SearchEngineRegistry(
            {
                "v1": SearchEngineRuntime(candidate_search, ranking_service),
                **(engine_runtimes or {}),
            }
        )

    def execute(
        self,
        *,
        query_feature: WindowFeature,
        query_candle_loader: Callable[[], list[Candle]],
        interval: CandleInterval,
        options: SearchOptions,
        rerank_weights: RankingWeights,
        query_source: QuerySourceType,
        pipeline_version: str = "v1",
    ) -> SearchExecutionResult:
        try: runtime = self.registry.require(pipeline_version)  # fmt: skip # noqa: E701
        except SearchEngineNotRegisteredError as exc:
            return SearchExecutionResult(
                status=SearchStatus.INVALID_REQUEST,
                warnings=[
                    WarningMessage(
                        code=WarningCode.INVALID_SEARCH_OPTION, message=str(exc)
                    )
                ],
            )

        ranking_service = runtime.ranking_service

        @cache
        def load_candles() -> list[Candle] | None:
            try:
                with measure_stage("query_candle_load"): return query_candle_loader()  # fmt: skip # noqa: E701
            except RepositoryError: return None  # fmt: skip # noqa: E701

        if pipeline_version == "v2":
            pattern = _retrieval_pattern(
                rerank_weights, query_feature, query_source, load_candles
            )
            if pattern is not None: options = replace(options, channel_pattern=pattern)  # fmt: skip # noqa: E701

        def score(candidate):
            return ranking_service.strategy.score(
                load_candles(), candidate, rerank_weights, query_source, query_feature
            )

        history = None
        partial_candidates = []
        dated = options.start_time_from is not None and options.end_time_to is not None
        try:
            with measure_stage("candidate_search"):
                if (
                    runtime.history_search
                    and runtime.supports_score_bounds()
                    and options.channel_pattern
                    and (
                        (query_source == QuerySourceType.DB_OHLCV and load_candles())
                        or (
                            query_source == QuerySourceType.IMAGE_EXTRACTED
                            and (query_feature.image_price_channels or dated)
                            and (
                                len(options.candidate_intervals) == 1
                                or (dated and query_feature.image_price_channels)
                            )
                        )
                    )
                ):
                    strategy = ranking_service.strategy
                    alignment = (strategy.dtw_band_fraction, strategy.dtw_warp_penalty)

                    def history(scope, minimum_score):
                        with measure_stage("candidate_price_history"):
                            return runtime.history_search(
                                query_feature,
                                interval,
                                scope,
                                alignment,
                                score,
                                minimum_score,
                            )

                    certified = history(options, 0.0)
                    if isinstance(certified, PartialHistoryCandidates):
                        partial_candidates = certified.candidates
                    elif certified is not None:
                        return (
                            SearchExecutionResult(
                                status=SearchStatus.OK, results=certified
                            )
                            if certified
                            else _no_candidates()
                        )
                candidates = runtime.search(query_feature, interval, options)
                # A bounded minute pool already contains every eligible start.
                if partial_candidates and not isinstance(candidates, BoundedWindowPool):
                    existing = {_window_identity(c) for c in candidates}
                    candidates = [
                        *candidates,
                        *(
                            c
                            for c in partial_candidates
                            if _window_identity(c) not in existing
                        ),
                    ]
        except RankingDataError:
            return SearchExecutionResult(
                status=SearchStatus.FAILED,
                warnings=[WarningMessage(code=WarningCode.RANKING_FAILED)],
            )
        except FeatureTableNotFoundError:
            return SearchExecutionResult(
                status=SearchStatus.NOT_FOUND,
                warnings=[
                    WarningMessage(
                        code=WarningCode.FEATURE_TABLE_NOT_FOUND,
                        message="fixed_window feature table is not available yet",
                    )
                ],
            )
        except SearchIndexNotReadyError: return _index_not_ready()  # fmt: skip # noqa: E701
        except RepositoryError as exc: return _repository_failure(exc)  # fmt: skip # noqa: E701

        monitoring = current_monitoring()
        if monitoring is not None:
            monitoring.candidates.observe(len(candidates))
        verify_interval = (
            history is not None
            and options.start_time_from is None
            and len(options.candidate_intervals) > 1
            and interval in options.candidate_intervals
        )
        if not candidates and not verify_interval: return _no_candidates()  # fmt: skip # noqa: E701

        query_candles = load_candles()
        if query_candles is None:
            return SearchExecutionResult(
                status=SearchStatus.FAILED,
                warnings=[WarningMessage(code=WarningCode.MARKET_DATA_LOOKUP_FAILED)],
            )

        try:
            with measure_stage("reranking"):
                if isinstance(candidates, BoundedWindowPool):
                    selected = candidates.select(
                        score, ranking_service.strategy.sort_key, options.top_k
                    )
                    if not selected: return _no_candidates()  # fmt: skip # noqa: E701
                    return SearchExecutionResult(
                        status=SearchStatus.OK, results=selected
                    )
                ranked_results = ranking_service.rerank(
                    query_candles=query_candles,
                    candidates=candidates,
                    weights=rerank_weights,
                    query_source=query_source,
                    query_feature=query_feature,
                )
            selected = runtime.result_selector(ranked_results, options.top_k)
            if runtime.counterpart_search is not None and selected:
                with measure_stage("candidate_market_counterparts"):
                    extra = runtime.counterpart_search(
                        [r.candidate for r in selected], query_feature, options
                    )
                if extra:
                    seen = {_window_identity(r.candidate) for r in ranked_results}
                    fresh = [
                        candidate
                        for candidate in extra
                        if _window_identity(candidate) not in seen
                    ]
                    if fresh:
                        with measure_stage("reranking"):
                            counterparts = ranking_service.rerank(
                                query_candles,
                                fresh,
                                rerank_weights,
                                query_source,
                                query_feature,
                            )
                        ranked_results = sorted(
                            [*ranked_results, *counterparts],
                            key=ranking_service.strategy.sort_key,
                        )
                        selected = runtime.result_selector(
                            ranked_results, options.top_k
                        )

            if verify_interval:
                # Overlap suppression is independent across intervals. The other
                # intervals supply a stable score floor even if every result in
                # the source interval is replaced. Retain equal scores for ties.
                others = runtime.result_selector(
                    [r for r in ranked_results if r.candidate.interval != interval],
                    options.top_k,
                )
                floor = others[-1].score if len(others) == options.top_k else 0.0
                verified = history(
                    replace(options, candidate_intervals=(interval,)), floor
                )
                if isinstance(verified, list): selected = runtime.result_selector([*others, *verified], options.top_k)  # fmt: skip # noqa: E701
                if not selected: return _no_candidates()  # fmt: skip # noqa: E701

        except SearchIndexNotReadyError: return _index_not_ready()  # fmt: skip # noqa: E701
        except RepositoryError as exc: return _repository_failure(exc)  # fmt: skip # noqa: E701
        except SearchDeadlineExceeded:
            logger.warning(
                "reranking exceeded the search deadline",
                extra={
                    "request_id": current_request_id(),
                    "failure_stage": "reranking",
                    "failure_reason": "deadline_exhausted",
                },
            )
            return SearchExecutionResult(
                status=SearchStatus.FAILED,
                failure_reason="deadline_exhausted",
                warnings=[WarningMessage(code=WarningCode.RANKING_FAILED)],
            )
        except RankingDataError:
            return SearchExecutionResult(
                status=SearchStatus.FAILED,
                warnings=[WarningMessage(code=WarningCode.RANKING_FAILED)],
            )

        return SearchExecutionResult(
            status=SearchStatus.OK,
            results=selected,
        )
