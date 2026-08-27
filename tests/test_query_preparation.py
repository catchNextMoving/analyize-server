from datetime import datetime, timedelta, timezone

from app.domain.enums import CandleInterval, QuerySourceType
from app.features.chart_metadata import ExtractedChartMetadata
from app.features.chart_shape import ImageShapeExtractor
from app.repositories.market_data import MarketDataRepository, build_fixture_candles
from app.schemas.analysis import DateRange
from app.services.market_symbol_resolver import ResolvedMarketSymbol
from app.services.query_preparation import QueryPreparationService
from app.services.query_preparation_models import PreparedQuery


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
        market_data=CompleteMarketDataRepository(),
        image_shape_extractor=ForbiddenImageShapeExtractor(),
        db_min_coverage_ratio=0.7,
        db_start_tolerance_intervals=2,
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
