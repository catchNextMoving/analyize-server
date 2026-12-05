from datetime import datetime, timedelta, timezone

import pytest
from image_support import CANDLE_PNG

from app.candle_features.models import CandleFeaturePoint
from app.chart_interpretation.metadata.models import ExtractedChartMetadata
from app.chart_interpretation.shape.chart_shape import (
    ImageExtractionQuality,
    ImageShapeExtractionResult,
    ImageShapeExtractor,
)
from app.contracts.search import DateRange
from app.market_data.adapters.memory_candles import build_fixture_candles
from app.market_data.models import ResolvedMarketSymbol
from app.market_data.ports import MarketDataRepository
from app.query_preparation.models import PreparationFailure, ResolvedQuerySource
from app.query_preparation.source import QuerySourceResolver
from app.shared.enums import CandleInterval


class EmptyMarketDataRepository(MarketDataRepository):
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
        return []


def _resolver(
    *,
    market_data: MarketDataRepository,
    image_shape_extractor: ImageShapeExtractor,
) -> QuerySourceResolver:
    return QuerySourceResolver(
        market_data=market_data,
        image_shape_extractor=image_shape_extractor,
        db_min_coverage_ratio=0.7,
        db_start_tolerance_intervals=2,
    )


@pytest.mark.parametrize(
    "image", [None, CANDLE_PNG], ids=["missing-image", "usable-image"]
)
def test_interior_db_gap_uses_image_evidence(image):
    start = datetime(2025, 1, 1, tzinfo=timezone.utc)
    interval = CandleInterval.ONE_HOUR
    candles = build_fixture_candles(
        symbol="BTCUSDT",
        interval=interval,
        start_time=start,
        step=timedelta(hours=1),
        count=24,
    )

    class InterruptedHistory:
        def get_candles(self, **_kwargs): return candles[:9]+candles[10:]  # fmt: skip

    market = ResolvedMarketSymbol(
        requested_symbol="BTCUSDT",
        symbol="BTCUSDT",
        asset_class="crypto",
        market_type="SPOT",
        exchange="BINANCE",
        base_asset="BTC",
        quote_asset="USDT",
        instrument_type="spot",
        data_provider="binance",
        listing_id=None,
    )
    result = _resolver(
        market_data=InterruptedHistory(), image_shape_extractor=ImageShapeExtractor()
    ).resolve(
        metadata=ExtractedChartMetadata(
            "BTCUSDT",
            interval,
            DateRange(start_time=start, end_time=start + timedelta(hours=24)),
            [],
        ),
        market_symbol=market,
        image_bytes=image,
    )
    assert "db_ohlcv_partial_coverage" in [w.code for w in result.warnings]
    if image:
        assert (
            isinstance(result, ResolvedQuerySource)
            and result.source == "image_extracted"
        )
        assert result.image_points
    else:
        assert isinstance(result, PreparationFailure)
        assert result.status == "needs_clarification" and result.missing_fields == (
            "image",
        )


def test_resolve_requests_image_reattachment_when_count_is_unknown() -> None:
    class UnknownCountImageShapeExtractor(ImageShapeExtractor):
        def extract_shape_points(self, metadata, image_bytes, target_window_size):
            return ImageShapeExtractionResult(
                points=[],
                quality=ImageExtractionQuality(candle_count_estimate=None),
                warnings=[],
            )

    failure = _resolver(
        market_data=EmptyMarketDataRepository(),
        image_shape_extractor=UnknownCountImageShapeExtractor(),
    ).resolve(
        metadata=ExtractedChartMetadata(
            symbol=None,
            interval=None,
            date_range=None,
            warnings=[],
        ),
        market_symbol=None,
        image_bytes=b"image",
    )

    assert isinstance(failure, PreparationFailure)
    assert failure.status == "needs_clarification"
    assert failure.missing_fields == ("image",)
    assert failure.warnings[-1].code == "image_candle_extraction_failed"


def test_resolve_rejects_low_quality_image_tail_through_public_contract() -> None:
    class RecentLagMarketDataRepository(MarketDataRepository):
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
                count=46,
            )

    class LowQualityImageShapeExtractor(ImageShapeExtractor):
        def extract_shape_points(self, metadata, image_bytes, target_window_size):
            assert target_window_size == 48
            return ImageShapeExtractionResult(
                points=[
                    CandleFeaturePoint(
                        price_level=index / 47,
                        signed_body_ratio=0.1,
                        upper_wick_ratio=0.05,
                        lower_wick_ratio=0.05,
                    )
                    for index in range(48)
                ],
                quality=ImageExtractionQuality(
                    chart_region_detected=True,
                    candle_count_estimate=48,
                    quality_score=0.34,
                ),
                warnings=[],
            )

    failure = _resolver(
        market_data=RecentLagMarketDataRepository(),
        image_shape_extractor=LowQualityImageShapeExtractor(),
    ).resolve(
        metadata=ExtractedChartMetadata(
            symbol="BTCUSDT",
            interval=CandleInterval.ONE_HOUR,
            date_range=DateRange(
                start_time=datetime(2024, 1, 1, tzinfo=timezone.utc),
                end_time=datetime(2024, 1, 3, tzinfo=timezone.utc),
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
        image_bytes=b"image",
    )

    assert isinstance(failure, PreparationFailure)
    assert failure.status == "not_found"
    assert [warning.code for warning in failure.warnings] == [
        "db_ohlcv_recent_lag",
        "image_tail_patch_failed",
    ]
