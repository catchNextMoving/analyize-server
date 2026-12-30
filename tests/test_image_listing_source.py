from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
from image_support import CANDLE_PNG

from app.application.bootstrap import build_analysis_service
from app.candle_features.encoding import candle_feature_points
from app.candle_features.models import CandleFeaturePoint
from app.chart_interpretation.metadata.models import ExtractedChartMetadata
from app.chart_interpretation.shape.shape_quality import (
    ImageExtractionQuality,
    ImageShapeExtractionResult,
)
from app.contracts.search import AnalysisSearchRequest, DateRange
from app.market_data.adapters.memory_candles import build_fixture_candles
from app.market_data.models import MarketSymbol
from app.shared.enums import CandleInterval, ProductForm
from app.shared.external_io import RepositoryUnavailable

START = datetime(2026, 5, 24, tzinfo=UTC)
END = datetime(2026, 12, 28, tzinfo=UTC)
FUTURES = MarketSymbol("MAGMAUSDT", "USD_M_FUTURES", "BINANCE", status="TRADING")
SPOT = replace(FUTURES, market_type="SPOT")
OTHER = replace(FUTURES, exchange="BYBIT")


@pytest.fixture
def image_search():
    metadata = ExtractedChartMetadata(
        symbol="MAGMAUSDT",
        interval=CandleInterval.ONE_DAY,
        date_range=DateRange(start_time=START, end_time=END),
        date_range_is_inferred=True,
        image_instrument_visible=True,
        image_interval_visible=True,
        confidence=0.85,
        warnings=[],
    )
    reader, catalog, candles, shape = Mock(), Mock(), Mock(), Mock()
    shape.extract_shape_points.return_value = ImageShapeExtractionResult(
        points=[CandleFeaturePoint(i / 143, 0.2, 0.1, 0.1) for i in range(144)],
        quality=ImageExtractionQuality(chart_region_detected=True, quality_score=0.8),
        warnings=[],
    )
    service = build_analysis_service(
        metadata_extractor=reader,
        market_symbol_repository=catalog,
        market_data=candles,
        image_shape_extractor=shape,
    )

    def run(
        listings, *, count=218, filters=None, integrated=False, daily=None, **fields
    ):
        reader.extract.return_value = replace(metadata, **fields)
        catalog.find_by_symbol.side_effect = [listings]
        candles.get_candles.return_value = (
            daily
            if daily is not None
            else build_fixture_candles(
                "MAGMAUSDT", CandleInterval.ONE_DAY, START, timedelta(days=1), count
            )
        )
        request = AnalysisSearchRequest.model_validate(
            {
                "request_id": "magma-daily",
                "search_pipeline_version": "v2",
                "search_options": {
                    "search_profile": "fixed_window",
                    "filters": filters or {},
                },
            }
        )
        search = service.search if integrated else service.extract_input_pattern
        response = search(request, image_bytes=CANDLE_PNG)
        catalog.find_by_symbol.assert_called_once_with("MAGMAUSDT")
        catalog.find_by_base_asset.assert_not_called()
        return response

    return run, candles.get_candles, shape.extract_shape_points


@pytest.mark.parametrize("missing_last_day", [True, False])
@pytest.mark.parametrize("integrated", [False, True])
def test_magma_daily_keeps_calendar_positions_across_october_gap(
    image_search, missing_last_day, integrated
):
    run, read, extract = image_search
    daily = build_fixture_candles(
        "MAGMAUSDT", CandleInterval.ONE_DAY, START, timedelta(days=1), 218
    )
    # The Nov 23 wick maps to display index 121, or 120 if the gap is squeezed out.
    daily[183] = replace(daily[183], high=1000.0)
    missing = {datetime(2026, 10, 28, tzinfo=UTC)}
    if missing_last_day: missing.add(datetime(2026, 12, 27, tzinfo=UTC))  # fmt: skip # noqa: E701
    rows = [c for c in daily if c.open_time not in missing]
    response = run([FUTURES], daily=rows, integrated=integrated)
    read.assert_called_once_with(
        symbol="MAGMAUSDT",
        interval=CandleInterval.ONE_DAY,
        start_time=START,
        end_time=END,
        exchange="BINANCE",
        market_type="USD_M_FUTURES",
    )
    assert response.status == "ok"
    pattern, context = response.input_pattern, response.search_context
    assert pattern.source_chart == context.source_chart
    assert pattern.exchange == "BINANCE"
    assert context.market_type == "USD_M_FUTURES"
    assert (context.range_start, context.range_end) == (START, END)
    if missing_last_day:
        assert len(rows) == 216
        assert pattern.extraction_method == "database_with_image_tail"
        assert context.query_source == "db_ohlcv_with_image_tail"
        assert pattern.extraction_confidence == round((216 + 0.8) / 217, 6)
        assert response.warnings[1].message.startswith("patched 1 recent")
        extract.assert_called_once()
    else:
        assert pattern.extraction_method == "database"
        assert context.query_source == "db_ohlcv"
        extract.assert_not_called()
    if integrated: assert response.query.detected_candle_count == 218  # fmt: skip # noqa: E701
    assert pattern.points[121].y == 1.0
    # Sample 103 lies between Oct 27 and Oct 29, two calendar days apart.
    left, right = candle_feature_points([daily[156], daily[158]])
    fraction = (103 * 217 / 143 - 156) / 2
    assert context.feature_vector[103 * 4 + 1] == pytest.approx(
        left.signed_body_ratio * (1 - fraction) + right.signed_body_ratio * fraction
    )


@pytest.mark.parametrize("shift_hours", [0, 12])
def test_duplicate_or_off_grid_candles_cannot_define_a_timeline(
    image_search, shift_hours
):
    run, _, extract = image_search
    daily = build_fixture_candles(
        "MAGMAUSDT", CandleInterval.ONE_DAY, START, timedelta(days=1), 218
    )
    daily[157] = replace(
        daily[157], open_time=daily[156].open_time + timedelta(hours=shift_hours)
    )
    response = run([FUTURES], daily=daily)
    assert response.search_context.query_source == "image_extracted"
    assert response.warnings[0].code == "db_ohlcv_partial_coverage"
    assert extract.call_args.kwargs["target_window_size"] is None


@pytest.mark.parametrize("integrated", [False, True])
def test_magma_daily_patches_two_consecutive_tail_days(image_search, integrated):
    run, read, extract = image_search
    response = run([FUTURES], count=216, integrated=integrated)
    read.assert_called_once_with(
        symbol="MAGMAUSDT",
        interval=CandleInterval.ONE_DAY,
        start_time=START,
        end_time=END,
        exchange="BINANCE",
        market_type="USD_M_FUTURES",
    )
    assert extract.call_args.kwargs["target_window_size"] == 144
    assert response.status == "ok"
    assert [w.code for w in response.warnings[:2]] == [
        "db_ohlcv_recent_lag",
        "image_tail_patched",
    ]
    body = response.model_dump(mode="json", by_alias=True)
    pattern, context = body["input_pattern"], body["search_context"]
    assert pattern["extractionMethod"] == "database_with_image_tail"
    assert pattern["extractionConfidence"] == round((216 + 2 * 0.8) / 218, 6)
    assert pattern["market"] == "BINANCE_USDT_FUTURES"
    assert pattern["sourceChart"] == context["sourceChart"]
    assert pattern["sourceChart"]["dateRangeIsInferred"]
    assert pattern["sourceChart"]["confidence"] == 0.85
    assert pattern["sourceChart"]["exchange"] == "BINANCE"
    assert context["querySource"] == "db_ohlcv_with_image_tail"
    assert context["market_type"] == "USD_M_FUTURES"
    assert context["symbol"] == "MAGMAUSDT"
    if integrated: assert response.query.detected_candle_count == 218  # fmt: skip # noqa: E701


@pytest.mark.parametrize(
    ("listings", "fields", "expected"),
    [
        ([FUTURES], {"symbol": " magma/usdt "}, FUTURES),
        ([FUTURES, SPOT], {"product_form": ProductForm.CASH}, SPOT),
        ([SPOT, FUTURES], {"instrument_type": "perpetual"}, FUTURES),
        ([SPOT, FUTURES], {"instrument_type": "futures"}, FUTURES),
        ([SPOT, FUTURES], {"instrument_type": "spot"}, SPOT),
        ([SPOT, replace(FUTURES, status="DELISTED")], {}, SPOT),
        ([FUTURES, OTHER], {"exchange": "Bybit"}, OTHER),
    ],
)
def test_complete_listing_uses_actual_source_market(
    image_search, listings, fields, expected
):
    run, read, extract = image_search
    response = run(
        listings, filters={"market_types": ["SPOT", "USD_M_FUTURES"]}, **fields
    )
    assert response.status == "ok"
    assert read.call_args.kwargs["market_type"] == expected.market_type
    assert read.call_args.kwargs["exchange"] == expected.exchange
    assert response.input_pattern.extraction_method == "database"
    assert response.search_context.market_type == expected.market_type
    assert response.search_context.query_source == "db_ohlcv"
    assert response.effective_search_options.filters.market_types == [
        "SPOT",
        "USD_M_FUTURES",
    ]
    extract.assert_not_called()


@pytest.mark.parametrize(
    ("listings", "fields"),
    [
        ([], {}),
        ([FUTURES, FUTURES], {}),
        ([FUTURES, OTHER], {}),
        ([SPOT, FUTURES], {}),
        ([FUTURES, SPOT], {"filters": {"market_types": ["SPOT"]}}),
        ([FUTURES], {"exchange": "Bybit"}),
        ([FUTURES], {"instrument_type": "spot"}),
        ([replace(FUTURES, market_type=None)], {}),
        ([replace(FUTURES, market_type="UNKNOWN")], {}),
        ([replace(FUTURES, exchange=None)], {}),
        ([replace(FUTURES, exchange="TRADINGVIEW")], {}),
        ([replace(FUTURES, asset_class="equity")], {}),
        (
            [FUTURES, replace(FUTURES, market_type="COIN_M_FUTURES")],
            {"product_form": ProductForm.DERIVATIVE},
        ),
        (
            [FUTURES, SPOT],
            {"instrument_type": "spot", "uncertain_fields": ("instrument_type",)},
        ),
        ([FUTURES], {"date_range": None}),
    ],
)
def test_unresolved_listing_or_missing_range_keeps_pixels(
    image_search, listings, fields
):
    run, read, extract = image_search
    response = run(listings, **fields)
    read.assert_not_called()
    assert extract.call_args.kwargs["target_window_size"] is None
    assert response.input_pattern.extraction_method == "image_fallback"
    assert response.search_context.query_source == "image_extracted"
    assert not response.warnings
    if "date_range" not in fields:
        assert response.search_context.market_type is None
        assert response.input_pattern.exchange == fields.get("exchange")


@pytest.mark.parametrize(
    ("count", "code"), [(100, "db_ohlcv_partial_coverage"), (0, "db_ohlcv_not_found")]
)
def test_known_listing_with_insufficient_candles_uses_pixels(image_search, count, code):
    run, read, extract = image_search
    response = run([FUTURES], count=count)
    read.assert_called_once()
    assert extract.call_args.kwargs["target_window_size"] is None
    assert response.input_pattern.extraction_method == "image_fallback"
    assert response.search_context.query_source == "image_extracted"
    assert [w.code for w in response.warnings] == [code, "image_extracted_fallback"]


def test_catalog_error_is_not_a_missing_listing(image_search):
    run, read, extract = image_search
    response = run(RepositoryUnavailable())
    assert response.status == "failed"
    assert [w.code for w in response.warnings] == ["market_symbol_lookup_failed"]
    read.assert_not_called()
    extract.assert_not_called()
