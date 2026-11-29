from dataclasses import replace
from datetime import datetime, timedelta, timezone
from statistics import mean

from app.candle_features.encoding import build_candle_window_feature
from app.candle_features.models import WindowFeature
from app.market_data.adapters.memory_candles import build_fixture_candles
from app.market_data.intervals import interval_duration
from app.market_data.listings import candidate_listing_from_market
from app.market_data.models import Candle
from app.shared.enums import CandleInterval, SearchProfile
from app.shared.numeric import linear_slope
from app.similarity_search.models import CandidateSegment
from app.similarity_search.similarity import l2_distance


def build_fixture_candidate(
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
