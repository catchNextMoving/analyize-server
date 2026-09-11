from dataclasses import asdict

from app.contracts.search import (
    CandidateListing,
    RerankWeights,
    ResultMetadata,
    ResultScores,
    ResultWindow,
    SearchResult,
)
from app.shared.enums import QuerySourceType
from app.similarity_search.models import CandidateSegment
from app.similarity_search.ranking_models import RankedCandidate, RankingWeights


def ranking_weights(weights: RerankWeights) -> RankingWeights:
    return RankingWeights(**weights.model_dump())


def search_result(result: RankedCandidate) -> SearchResult:
    candidate = result.candidate
    query_source = result.query_source
    scores = ResultScores(**asdict(result.scores))
    return SearchResult(
        rank=result.rank,
        symbol=candidate.symbol,
        interval=candidate.interval,
        start_time=candidate.start_time,
        end_time=candidate.end_time,
        window=ResultWindow(
            search_profile=candidate.search_profile,
            window_size=candidate.window_size,
        ),
        distance=result.distance,
        score=result.score,
        scores=scores,
        metadata=ResultMetadata(
            market_type=candidate.market_type,
            price_change_pct=candidate.price_change_pct,
            volatility=candidate.volatility,
            avg_quote_volume=candidate.avg_quote_volume,
            max_quote_volume=candidate.max_quote_volume,
            total_quote_volume=candidate.total_quote_volume,
            volume_spike_ratio=candidate.volume_spike_ratio,
            volume_trend_slope=candidate.volume_trend_slope,
        ),
        candidate_listing=CandidateListing(
            listing_id=candidate.listing.listing_id,
            symbol=candidate.listing.symbol,
            display_name=candidate.listing.display_name,
            asset_class=candidate.listing.asset_class,
            exchange=candidate.listing.exchange,
            market_type=candidate.listing.market_type,
            instrument_type=candidate.listing.instrument_type,
            product_form=candidate.listing.product_form,
            data_provider=candidate.listing.data_provider,
            currency=candidate.listing.currency,
        ),
        chart_data_ref=_chart_data_ref(candidate),
        explanation=_explanation(query_source),
    )


def _explanation(query_source: QuerySourceType) -> str:
    if query_source == QuerySourceType.DB_OHLCV_WITH_IMAGE_TAIL:
        return "Fixed-window price shape and candle structure were reranked with missing tail candles patched from image structure; volume and volatility weights were disabled."
    if query_source == QuerySourceType.IMAGE_EXTRACTED:
        return "Fixed-window price shape and candle structure were reranked with image-extracted volume and volatility weights disabled."
    return (
        "Fixed-window price shape and candle structure were reranked from source OHLCV."
    )


def _chart_data_ref(candidate: CandidateSegment) -> str:
    return (
        f"ohlcv:{candidate.listing.listing_id}:{candidate.interval.value}:"
        f"{candidate.start_time.isoformat()}:{candidate.end_time.isoformat()}"
    )
