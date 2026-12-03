from datetime import datetime, timedelta, timezone

from app.chart_interpretation.metadata.models import ExtractedChartMetadata
from app.chart_interpretation.shape.chart_shape import ImageShapeExtractor
from app.contracts.search import DateRange
from app.market_data.adapters.memory_candles import build_fixture_candles
from app.market_data.models import ResolvedMarketSymbol
from app.market_data.ports import MarketDataRepository
from app.query_preparation.assembly import QueryFeatureAssembler
from app.query_preparation.models import PreparedQuery
from app.query_preparation.preparation import QueryPreparationService
from app.query_preparation.source import QuerySourceResolver
from app.shared.enums import CandleInterval, QuerySourceType


class CompleteMarketDataRepository(MarketDataRepository):
    def get_candles(
        self,
        symbol,
        interval,
        start_time,
        end_time,
        *,
        exchange=None,
        market_type=None,
    ):
        return build_fixture_candles(
            symbol=symbol,
            interval=interval,
            start_time=start_time,
            step=timedelta(hours=1),
            count=12,
        )


class ForbiddenImageShapeExtractor(ImageShapeExtractor):
    def extract_shape_points(self, metadata, image_bytes, target_window_size):
        raise AssertionError("complete DB coverage must not use image fallback")


def test_prepare_coordinates_resolver_and_assembler_through_public_contract() -> None:
    service = QueryPreparationService(
        source_resolver=QuerySourceResolver(
            market_data=CompleteMarketDataRepository(),
            image_shape_extractor=ForbiddenImageShapeExtractor(),
            db_min_coverage_ratio=0.7,
            db_start_tolerance_intervals=2,
        ),
        feature_assembler=QueryFeatureAssembler(),
    )

    prepared = service.prepare(
        metadata=ExtractedChartMetadata(
            symbol="BTCUSDT",
            interval=CandleInterval.ONE_HOUR,
            date_range=DateRange(
                start_time=datetime(2024, 1, 1, tzinfo=timezone.utc),
                end_time=datetime(2024, 1, 1, 12, tzinfo=timezone.utc),
            ),
            warnings=[],
        ),
        market_symbol=ResolvedMarketSymbol(
            requested_symbol="BTCUSDT",
            symbol="BTCUSDT",
            asset_class="crypto",
            market_type="USD_M_FUTURES",
            exchange="BINANCE",
            base_asset="BTC",
            quote_asset="USDT",
            instrument_type="perpetual_future",
            data_provider="binance",
            listing_id="binance:usd_m_futures:btcusdt",
        ),
        image_bytes=b"unused",
    )

    assert isinstance(prepared, PreparedQuery)
    assert prepared.source == QuerySourceType.DB_OHLCV
    assert prepared.detected_candle_count == 12
    assert prepared.feature.window_size == 12
