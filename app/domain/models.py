from dataclasses import dataclass
from datetime import datetime

from app.domain.enums import CandleInterval, DistanceMetric, ProductForm, SearchProfile


SUPPORTED_WINDOW_SIZES = (12, 24, 48, 72, 96, 120, 144)
WINDOW_STRIDES = {
    12: 4,
    24: 8,
    48: 12,
    72: 12,
    96: 12,
    120: 12,
    144: 12,
}
PER_CANDLE_FEATURE_COUNT = 4
FEATURE_VERSION = "chart-window-v1"
CONTEXT_SCHEMA_VERSION = "chart-search-context-v1"
DEFAULT_RESULT_LIMIT = 20
CANDIDATE_POOL_MULTIPLIER = 5


@dataclass(frozen=True)
class Candle:
    open_time: datetime
    close_time: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0
    quote_volume: float = 0.0


@dataclass(frozen=True)
class CandleFeaturePoint:
    price_level: float
    signed_body_ratio: float
    upper_wick_ratio: float
    lower_wick_ratio: float
    volume_ratio: float | None = None


@dataclass(frozen=True)
class SearchOptions:
    search_profile: SearchProfile = SearchProfile.FIXED_WINDOW
    top_k: int = DEFAULT_RESULT_LIMIT
    candidate_pool_size: int = DEFAULT_RESULT_LIMIT * CANDIDATE_POOL_MULTIPLIER
    distance_metric: DistanceMetric = DistanceMetric.L2
    candidate_intervals: tuple[CandleInterval, ...] = ()
    market_types: tuple[str, ...] = ()
    asset_classes: tuple[str, ...] = ()
    instrument_types: tuple[str, ...] = ()
    product_forms: tuple[ProductForm, ...] = ()
    include_symbols: tuple[str, ...] = ()
    start_time_from: datetime | None = None
    end_time_to: datetime | None = None
    exclude_symbols: tuple[str, ...] = ()
    min_avg_quote_volume: float | None = None
    min_max_quote_volume: float | None = None
    min_total_quote_volume: float | None = None
    min_volume_spike_ratio: float | None = None


@dataclass(frozen=True)
class WindowFeature:
    window_size: int
    dimension: int
    feature_version: str
    vector: list[float]


@dataclass(frozen=True)
class CandidateListing:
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
class CandidateSegment:
    candidate_id: str
    listing: CandidateListing
    interval: CandleInterval
    search_profile: SearchProfile
    window_size: int
    start_time: datetime
    end_time: datetime
    vector_distance: float
    candles: list[Candle]
    price_change_pct: float | None = None
    volatility: float | None = None
    avg_quote_volume: float | None = None
    max_quote_volume: float | None = None
    total_quote_volume: float | None = None
    volume_spike_ratio: float | None = None
    volume_trend_slope: float | None = None

    @property
    def symbol(self) -> str:
        return self.listing.symbol

    @property
    def market_type(self) -> str | None:
        return self.listing.market_type
