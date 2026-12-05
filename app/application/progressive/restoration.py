from app.candle_features.models import WindowFeature
from app.contracts.search import SearchContext, SearchResultsRequest
from app.market_data.intervals import has_contiguous_opens
from app.market_data.models import Candle
from app.market_data.ports import MarketDataRepository
from app.shared.enums import CandleInterval, QuerySourceType


class QueryCandleLoader:
    """Reload reranking candles only when candidate execution asks for them."""

    def __init__(self, market_data: MarketDataRepository) -> None:
        self.market_data = market_data

    def load(
        self,
        search_context: SearchContext,
        interval: CandleInterval | None,
    ) -> list[Candle]:
        if search_context.query_source != QuerySourceType.DB_OHLCV:
            return []
        if (
            interval is None
            or search_context.range_start is None
            or search_context.range_end is None
        ):
            return []
        source_exchange = (
            search_context.source_chart.exchange
            if search_context.source_chart is not None
            else None
        )
        if (
            not search_context.symbol
            or not search_context.market_type
            or not source_exchange
        ):
            return []
        candles = self.market_data.get_candles(
            symbol=search_context.symbol,
            interval=interval,
            start_time=search_context.range_start,
            end_time=search_context.range_end,
            exchange=source_exchange,
            market_type=search_context.market_type,
        )
        return candles if has_contiguous_opens(candles, interval) else []


def progressive_interval(request: SearchResultsRequest) -> CandleInterval | None:
    if not request.search_context.timeframe:
        return None
    try:
        return CandleInterval(request.search_context.timeframe)
    except TypeError, ValueError:
        return None


def feature_from_progressive_request(
    request: SearchResultsRequest,
) -> WindowFeature:
    return WindowFeature(
        window_size=request.search_context.window_size,
        image_price_channels=request.search_context.image_price_channels or (),
        image_price_mask=request.search_context.image_price_mask or (),
        dimension=len(request.search_context.feature_vector),
        feature_version=request.search_context.feature_version,
        vector=[float(value) for value in request.search_context.feature_vector],
    )
