from dataclasses import dataclass
from datetime import datetime

from app.shared.enums import ProductForm
from app.shared.validation import require_aware_datetime, require_finite


@dataclass(frozen=True)
class Candle:
    open_time: datetime
    close_time: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0
    quote_volume: float | None = None

    def __post_init__(self) -> None:
        require_aware_datetime(self.open_time, "open_time")
        require_aware_datetime(self.close_time, "close_time")
        if self.close_time <= self.open_time:
            raise ValueError("close_time must be later than open_time")
        for field_name in ("open", "high", "low", "close", "volume"):
            require_finite(getattr(self, field_name), field_name)
        if self.quote_volume is not None:
            require_finite(self.quote_volume, "quote_volume")
        if min(self.open, self.high, self.low, self.close) <= 0:
            raise ValueError("OHLC prices must be greater than zero")
        if self.high < max(self.open, self.close) or self.low > min(
            self.open, self.close
        ):
            raise ValueError("OHLC prices do not form a valid candle")
        if self.volume < 0 or (self.quote_volume is not None and self.quote_volume < 0):
            raise ValueError("volume values must be non-negative")


@dataclass(frozen=True)
class CandidateListingRecord:
    listing_id: str
    symbol: str
    display_name: str
    asset_class: str
    exchange: str | None
    market_type: str | None
    instrument_type: str | None
    product_form: ProductForm
    data_provider: str | None = None
    currency: str | None = None


@dataclass(frozen=True)
class MarketSymbol:
    symbol: str
    market_type: str | None = None
    exchange: str | None = None
    base_asset: str | None = None
    quote_asset: str | None = None
    status: str | None = None
    asset_class: str | None = None


@dataclass(frozen=True)
class ResolvedMarketSymbol:
    requested_symbol: str
    symbol: str
    asset_class: str
    market_type: str | None
    exchange: str | None
    base_asset: str | None
    quote_asset: str | None
    instrument_type: str
    data_provider: str | None
    listing_id: str | None
    is_inferred: bool = False
    is_ambiguous: bool = False
