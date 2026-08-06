from datetime import datetime, timedelta, timezone

from app.domain.enums import CandleInterval, SearchProfile
from app.domain.listings import candidate_listing_from_market
from app.domain.models import CandidateSegment, Candle
from app.schemas.analysis import RerankWeights
from app.services.ranking_service import RankingService


def test_reranking_prefers_matching_price_direction() -> None:
    query_candles = _candles_from_closes([100, 102, 101, 104, 107, 106, 109, 112, 111, 115, 118, 117])
    matching_candidate = _candidate("matching", _candles_from_closes([50, 51, 50.5, 52, 53.5, 53, 54.5, 56, 55.5, 57.5, 59, 58.5]))
    opposite_candidate = _candidate("opposite", _candles_from_closes([118, 115, 116, 113, 110, 111, 108, 105, 106, 103, 100, 101]))

    results = RankingService().rerank(
        query_candles=query_candles,
        candidates=[opposite_candidate, matching_candidate],
        weights=RerankWeights(price_shape=1.0, candle_shape=0.0, wick=0.0, volume_pattern=0.0, volatility=0.0),
    )

    assert results[0].chart_data_ref.startswith("ohlcv:binance-perp-matching")
    assert results[0].scores.price_shape > results[1].scores.price_shape


def test_reranking_uses_volume_pattern_for_db_ohlcv_source() -> None:
    closes = [100, 101, 102, 103, 104, 105, 106, 107, 108, 109, 110, 111]
    volumes = [100, 120, 140, 180, 260, 420, 700, 1100, 900, 760, 1500, 2100]
    query_candles = _candles_from_closes(closes, volumes=volumes)
    matching_volume = _candidate("matching-volume", _candles_from_closes(closes, volumes=volumes))
    flat_volume = _candidate("flat-volume", _candles_from_closes(closes, volumes=[300] * len(closes)))

    results = RankingService().rerank(
        query_candles=query_candles,
        candidates=[flat_volume, matching_volume],
        weights=RerankWeights(price_shape=0.0, candle_shape=0.0, wick=0.0, volume_pattern=1.0, volatility=0.0),
    )

    assert results[0].chart_data_ref.startswith("ohlcv:binance-perp-matching-volume")
    assert results[0].scores.volume_pattern > results[1].scores.volume_pattern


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


def _candles_from_closes(closes: list[float], volumes: list[float] | None = None) -> list[Candle]:
    start_time = datetime(2024, 1, 1, tzinfo=timezone.utc)
    resolved_volumes = volumes or [1000 + index * 10 for index in range(len(closes))]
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
                quote_volume=volume * close,
            )
        )
    return candles
