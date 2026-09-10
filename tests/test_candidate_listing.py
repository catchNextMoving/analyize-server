from datetime import datetime, timezone

from app.market_data.intervals import interval_duration
from app.market_data.listings import candidate_listing_from_market
from app.market_data.models import Candle
from app.shared.enums import CandleInterval, ProductForm, SearchProfile
from app.similarity_search.candidate_policy import passes_candidate_filters
from app.similarity_search.models import CandidateSegment, SearchOptions


def test_candidate_listing_keeps_identity_and_product_form_separate() -> None:
    stock = _candidate(
        listing=candidate_listing_from_market(
            listing_id="krx-kosdaq-476060",
            symbol="476060",
            display_name="온코닉테라퓨틱스",
            exchange="KRX",
            market_type="KOSDAQ",
            asset_class="equity",
            instrument_type="common_stock",
            product_form=ProductForm.CASH,
        )
    )
    crypto_spot = _candidate(
        listing=candidate_listing_from_market(
            symbol="BTCUSDT",
            exchange="BINANCE",
            market_type="SPOT",
        )
    )
    crypto_perpetual = _candidate(
        listing=candidate_listing_from_market(
            symbol="BTCUSDT",
            exchange="BINANCE",
            market_type="USD_M_FUTURES",
        )
    )

    cash_scope = SearchOptions(product_forms=(ProductForm.CASH,))
    assert passes_candidate_filters(stock, cash_scope)
    assert passes_candidate_filters(crypto_spot, cash_scope)
    assert not passes_candidate_filters(crypto_perpetual, cash_scope)

    equity_cash_scope = SearchOptions(
        asset_classes=("equity",),
        product_forms=(ProductForm.CASH,),
    )
    assert passes_candidate_filters(stock, equity_cash_scope)
    assert not passes_candidate_filters(crypto_spot, equity_cash_scope)

    exact_instrument_scope = SearchOptions(instrument_types=("common_stock",))
    assert passes_candidate_filters(stock, exact_instrument_scope)
    assert not passes_candidate_filters(crypto_spot, exact_instrument_scope)


def test_legacy_crypto_market_is_normalized_at_repository_boundary() -> None:
    spot = candidate_listing_from_market(
        symbol="BTCUSDT",
        exchange="BINANCE",
        market_type="SPOT",
    )
    perpetual = candidate_listing_from_market(
        symbol="BTCUSDT",
        exchange="BINANCE",
        market_type="USD_M_FUTURES",
    )
    coin_m_perpetual = candidate_listing_from_market(
        symbol="BTCUSD",
        exchange="BINANCE",
        market_type="COIN_M_FUTURES",
    )

    assert spot.listing_id == "binance-spot-btcusdt"
    assert spot.instrument_type == "spot_pair"
    assert spot.product_form == ProductForm.CASH
    assert perpetual.listing_id == "binance-perp-btcusdt"
    assert perpetual.instrument_type == "perpetual_future"
    assert perpetual.product_form == ProductForm.DERIVATIVE
    assert coin_m_perpetual.listing_id == "binance-coinm-perp-btcusd"


def test_short_interval_candidate_scope_is_enforced() -> None:
    supported_spot = _candidate(
        listing=candidate_listing_from_market(
            symbol="BTCUSDT",
            exchange="BINANCE",
            market_type="SPOT",
        ),
        interval=CandleInterval.FIVE_MINUTES,
    )
    unsupported_symbol = _candidate(
        listing=candidate_listing_from_market(
            symbol="SOLUSDT",
            exchange="BINANCE",
            market_type="SPOT",
        ),
        interval=CandleInterval.FIFTEEN_MINUTES,
    )
    unsupported_exchange = _candidate(
        listing=candidate_listing_from_market(
            symbol="ETHUSDT",
            exchange="BYBIT",
            market_type="USD_M_FUTURES",
        ),
        interval=CandleInterval.THIRTY_MINUTES,
    )

    assert passes_candidate_filters(supported_spot, SearchOptions())
    assert not passes_candidate_filters(unsupported_symbol, SearchOptions())
    assert not passes_candidate_filters(unsupported_exchange, SearchOptions())


def _candidate(
    *,
    listing,
    interval: CandleInterval = CandleInterval.ONE_HOUR,
) -> CandidateSegment:
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    step = interval_duration(interval)
    candles = [
        Candle(
            open_time=start + step * index,
            close_time=start + step * (index + 1),
            open=100 + index,
            high=101 + index,
            low=99 + index,
            close=100 + index,
        )
        for index in range(12)
    ]
    return CandidateSegment(
        candidate_id=listing.listing_id,
        listing=listing,
        interval=interval,
        search_profile=SearchProfile.FIXED_WINDOW,
        window_size=12,
        start_time=candles[0].open_time,
        end_time=candles[-1].close_time,
        vector_distance=0.0,
        candles=candles,
    )
