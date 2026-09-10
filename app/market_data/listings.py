from __future__ import annotations

from app.market_data.models import CandidateListingRecord
from app.shared.enums import ProductForm

CRYPTO_EXCHANGES = frozenset(
    {"BINANCE", "BYBIT", "OKX", "UPBIT", "BITHUMB", "COINBASE"}
)


def candidate_listing_from_market(
    *,
    symbol: str,
    exchange: str | None,
    market_type: str | None,
    market_symbol_id: int | str | None = None,
    listing_id: str | None = None,
    display_name: str | None = None,
    asset_class: str | None = None,
    instrument_type: str | None = None,
    product_form: ProductForm | str | None = None,
    data_provider: str | None = None,
    currency: str | None = None,
) -> CandidateListingRecord:
    normalized_symbol = symbol.strip().upper()
    normalized_exchange = _optional_upper(exchange)
    normalized_market_type = _optional_upper(market_type)
    resolved_asset_class = (
        (asset_class or _asset_class(normalized_exchange)).strip().lower()
    )
    resolved_instrument_type = (
        instrument_type.strip().lower()
        if instrument_type
        else instrument_type_for_market_type(normalized_market_type)
    )
    resolved_product_form = normalize_product_form(
        product_form
    ) or product_form_for_instrument_type(resolved_instrument_type)
    resolved_listing_id = listing_id or listing_id_for_market(
        exchange=normalized_exchange,
        market_type=normalized_market_type,
        symbol=normalized_symbol,
        market_symbol_id=market_symbol_id,
    )
    return CandidateListingRecord(
        listing_id=resolved_listing_id,
        symbol=normalized_symbol,
        display_name=(display_name or normalized_symbol).strip(),
        asset_class=resolved_asset_class,
        exchange=normalized_exchange,
        market_type=normalized_market_type,
        instrument_type=resolved_instrument_type,
        product_form=resolved_product_form,
        data_provider=(data_provider or normalized_exchange).lower()
        if (data_provider or normalized_exchange)
        else None,
        currency=_optional_upper(currency),
    )


def listing_id_for_market(
    *,
    exchange: str | None,
    market_type: str | None,
    symbol: str,
    market_symbol_id: int | str | None = None,
) -> str:
    if exchange and market_type:
        market_slug = {
            "USD_M_FUTURES": "perp",
            "COIN_M_FUTURES": "coinm-perp",
            "SPOT": "spot",
        }.get(market_type.upper(), market_type.lower().replace("_", "-"))
        return f"{exchange.lower()}-{market_slug}-{symbol.lower()}"
    if market_symbol_id is not None:
        return f"market-symbol-{market_symbol_id}"
    raise ValueError(
        "candidate listing requires listing_id or a resolvable market identity"
    )


def instrument_type_for_market_type(market_type: str | None) -> str | None:
    if market_type == "SPOT":
        return "spot_pair"
    if market_type == "USD_M_FUTURES":
        return "perpetual_future"
    if market_type == "COIN_M_FUTURES":
        return "futures_contract"
    return None


def product_form_for_instrument_type(instrument_type: str | None) -> ProductForm:
    if not instrument_type:
        return ProductForm.UNKNOWN
    normalized = instrument_type.strip().lower()
    if normalized in {
        "common_stock",
        "preferred_stock",
        "stock",
        "etf",
        "etn",
        "spot",
        "spot_pair",
        "cash",
    }:
        return ProductForm.CASH
    if normalized in {
        "future",
        "futures",
        "futures_contract",
        "stock_future",
        "perpetual",
        "perpetual_future",
        "option",
        "warrant",
        "derivative",
    }:
        return ProductForm.DERIVATIVE
    return ProductForm.UNKNOWN


def normalize_product_form(value: ProductForm | str | None) -> ProductForm | None:
    if value is None:
        return None
    if isinstance(value, ProductForm):
        return value
    try:
        return ProductForm(value.strip().lower())
    except ValueError:
        return ProductForm.UNKNOWN


def _asset_class(exchange: str | None) -> str:
    if exchange in CRYPTO_EXCHANGES:
        return "crypto"
    return "unknown"


def _optional_upper(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip().upper()
    return normalized or None
