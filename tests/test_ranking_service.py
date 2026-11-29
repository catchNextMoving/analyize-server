from datetime import datetime, timedelta, timezone

import pytest

from app.candle_features.models import WindowFeature
from app.market_data.listings import candidate_listing_from_market
from app.market_data.models import Candle
from app.shared.enums import CandleInterval, SearchProfile
from app.similarity_search.models import CandidateSegment
from app.similarity_search.ranking import RankingService
from app.similarity_search.ranking_models import RankingDataError, RankingWeights


def test_reranking_prefers_matching_price_direction() -> None:
    query_candles = _candles_from_closes(
        [100, 102, 101, 104, 107, 106, 109, 112, 111, 115, 118, 117]
    )
    matching_candidate = _candidate(
        "matching",
        _candles_from_closes(
            [50, 51, 50.5, 52, 53.5, 53, 54.5, 56, 55.5, 57.5, 59, 58.5]
        ),
    )
    opposite_candidate = _candidate(
        "opposite",
        _candles_from_closes(
            [118, 115, 116, 113, 110, 111, 108, 105, 106, 103, 100, 101]
        ),
    )

    results = RankingService().rerank(
        query_candles=query_candles,
        candidates=[opposite_candidate, matching_candidate],
        weights=RankingWeights(
            price_shape=1.0,
            candle_shape=0.0,
            wick=0.0,
            volume_pattern=0.0,
            volatility=0.0,
        ),
    )

    assert results[0].candidate.listing.listing_id == "binance-perp-matching"
    assert results[0].scores.price_shape > results[1].scores.price_shape


def test_reranking_uses_volume_pattern_for_db_ohlcv_source() -> None:
    closes = [100, 101, 102, 103, 104, 105, 106, 107, 108, 109, 110, 111]
    volumes = [100, 120, 140, 180, 260, 420, 700, 1100, 900, 760, 1500, 2100]
    query_candles = _candles_from_closes(closes, volumes=volumes)
    matching_volume = _candidate(
        "matching-volume", _candles_from_closes(closes, volumes=volumes)
    )
    flat_volume = _candidate(
        "flat-volume", _candles_from_closes(closes, volumes=[300] * len(closes))
    )

    results = RankingService().rerank(
        query_candles=query_candles,
        candidates=[flat_volume, matching_volume],
        weights=RankingWeights(
            price_shape=0.0,
            candle_shape=0.0,
            wick=0.0,
            volume_pattern=1.0,
            volatility=0.0,
        ),
    )

    assert results[0].candidate.listing.listing_id == "binance-perp-matching-volume"
    assert results[0].scores.volume_pattern > results[1].scores.volume_pattern


def test_reranking_rejects_mismatched_feature_window() -> None:
    candles = _candles_from_closes([100 + index for index in range(12)])
    candidate = _candidate("window-12", candles)
    query_feature = WindowFeature(
        window_size=24,
        dimension=96,
        feature_version="chart-window-v1",
        vector=[0.0] * 96,
    )

    with pytest.raises(RankingDataError, match="window sizes"):
        RankingService().rerank(
            query_candles=[],
            candidates=[candidate],
            weights=RankingWeights(
                price_shape=1.0,
                candle_shape=0.0,
                wick=0.0,
                volume_pattern=0.0,
                volatility=0.0,
            ),
            query_feature=query_feature,
        )


def test_reranking_rejects_mismatched_feature_version() -> None:
    candles = _candles_from_closes([100 + index for index in range(12)])
    candidate = _candidate("feature-v1", candles)
    query_feature = WindowFeature(
        window_size=12,
        dimension=48,
        feature_version="chart-window-v2",
        vector=[0.0] * 48,
    )

    with pytest.raises(RankingDataError, match="feature versions"):
        RankingService().rerank(
            query_candles=[],
            candidates=[candidate],
            weights=RankingWeights(
                price_shape=1.0,
                candle_shape=0.0,
                wick=0.0,
                volume_pattern=0.0,
                volatility=0.0,
            ),
            query_feature=query_feature,
        )


def test_reranking_preserves_candidate_order_for_exact_ties() -> None:
    candles = _candles_from_closes([100 + index for index in range(12)])
    results = RankingService().rerank(
        query_candles=candles,
        candidates=[
            _candidate("tie-b", candles),
            _candidate("tie-a", candles),
        ],
        weights=RankingWeights(
            price_shape=1.0,
            candle_shape=0.0,
            wick=0.0,
            volume_pattern=0.0,
            volatility=0.0,
        ),
    )

    assert results[0].candidate.candidate_id == "tie-b"
    assert results[1].candidate.candidate_id == "tie-a"


def test_reranking_does_not_replace_missing_quote_volume_with_base_volume() -> None:
    closes = [100 + index for index in range(12)]
    candles = _candles_from_closes(closes, include_quote_volume=False)
    result = RankingService().rerank(
        query_candles=candles,
        candidates=[_candidate("missing-quote-volume", candles)],
        weights=RankingWeights(
            price_shape=0.0,
            candle_shape=0.0,
            wick=0.0,
            volume_pattern=1.0,
            volatility=0.0,
        ),
    )[0]

    assert result.scores.volume_pattern == 0.0


def test_reranking_preserves_zero_quote_volume() -> None:
    closes = [100 + index for index in range(12)]
    query_candles = _candles_from_closes(
        closes,
        volumes=[100 + index * 100 for index in range(12)],
        quote_volumes=[0.0] * 12,
    )
    candidate_candles = _candles_from_closes(
        closes,
        volumes=[1200 - index * 100 for index in range(12)],
        quote_volumes=[0.0] * 12,
    )
    result = RankingService().rerank(
        query_candles=query_candles,
        candidates=[_candidate("zero-quote-volume", candidate_candles)],
        weights=RankingWeights(
            price_shape=0.0,
            candle_shape=0.0,
            wick=0.0,
            volume_pattern=1.0,
            volatility=0.0,
        ),
    )[0]

    assert result.scores.volume_pattern == 1.0


def _candidate(candidate_id: str, candles: list[Candle]) -> CandidateSegment:
    return CandidateSegment(
        candidate_id=candidate_id,
        listing=candidate_listing_from_market(
            symbol=candidate_id.upper(),
            exchange="BINANCE",
            market_type="USD_M_FUTURES",
        ),
        interval=CandleInterval.ONE_HOUR,
        search_profile=SearchProfile.FIXED_WINDOW,
        window_size=len(candles),
        start_time=candles[0].open_time,
        end_time=candles[-1].close_time,
        vector_distance=0.0,
        candles=candles,
    )


def _candles_from_closes(
    closes: list[float],
    volumes: list[float] | None = None,
    *,
    quote_volumes: list[float | None] | None = None,
    include_quote_volume: bool = True,
) -> list[Candle]:
    start_time = datetime(2024, 1, 1, tzinfo=timezone.utc)
    resolved_volumes = (
        volumes
        if volumes is not None
        else [1000 + index * 10 for index in range(len(closes))]
    )
    if quote_volumes is not None:
        resolved_quote_volumes = quote_volumes
    elif include_quote_volume:
        resolved_quote_volumes = [
            volume * close
            for volume, close in zip(resolved_volumes, closes, strict=True)
        ]
    else:
        resolved_quote_volumes = [None] * len(closes)
    candles: list[Candle] = []
    for index, close in enumerate(closes):
        open_price = closes[index - 1] if index else close
        high = max(open_price, close) * 1.01
        low = min(open_price, close) * 0.99
        volume = resolved_volumes[index]
        candles.append(
            Candle(
                open_time=start_time + timedelta(hours=index),
                close_time=start_time + timedelta(hours=index + 1),
                open=open_price,
                high=high,
                low=low,
                close=close,
                volume=volume,
                quote_volume=resolved_quote_volumes[index],
            )
        )
    return candles


@pytest.mark.parametrize("value", [-1.0, float("nan"), float("inf"), float("-inf")])
def test_internal_ranking_weights_reject_invalid_values(value) -> None:
    with pytest.raises(ValueError, match="finite and non-negative"):
        RankingWeights(price_shape=value)


def test_internal_ranking_weights_reject_all_zero_values() -> None:
    with pytest.raises(ValueError, match="greater than zero"):
        RankingWeights(0, 0, 0, 0, 0)
