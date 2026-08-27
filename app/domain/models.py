from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from typing import Literal, TypeAlias

from app.domain.enums import CandleInterval, DistanceMetric, ProductForm, SearchProfile
from app.domain.intervals import interval_duration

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
ResultLimit: TypeAlias = Literal[10, 20, 30]
DEFAULT_RESULT_LIMIT: ResultLimit = 20
ALLOWED_RESULT_LIMITS: tuple[ResultLimit, ...] = (10, 20, 30)
CANDIDATE_POOL_MULTIPLIER = 10


def _require_aware_datetime(value: datetime, field_name: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")


def _require_finite(value: float, field_name: str) -> None:
    if not isfinite(value):
        raise ValueError(f"{field_name} must be finite")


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
        _require_aware_datetime(self.open_time, "open_time")
        _require_aware_datetime(self.close_time, "close_time")
        if self.close_time <= self.open_time:
            raise ValueError("close_time must be later than open_time")
        for field_name in ("open", "high", "low", "close", "volume"):
            _require_finite(getattr(self, field_name), field_name)
        if self.quote_volume is not None:
            _require_finite(self.quote_volume, "quote_volume")
        if min(self.open, self.high, self.low, self.close) <= 0:
            raise ValueError("OHLC prices must be greater than zero")
        if self.high < max(self.open, self.close) or self.low > min(
            self.open, self.close
        ):
            raise ValueError("OHLC prices do not form a valid candle")
        if self.volume < 0 or (self.quote_volume is not None and self.quote_volume < 0):
            raise ValueError("volume values must be non-negative")


@dataclass(frozen=True)
class CandleFeaturePoint:
    price_level: float
    signed_body_ratio: float
    upper_wick_ratio: float
    lower_wick_ratio: float
    volume_ratio: float | None = None

    def __post_init__(self) -> None:
        for field_name in (
            "price_level",
            "signed_body_ratio",
            "upper_wick_ratio",
            "lower_wick_ratio",
        ):
            _require_finite(getattr(self, field_name), field_name)
        if self.volume_ratio is not None:
            _require_finite(self.volume_ratio, "volume_ratio")


@dataclass(frozen=True)
class SearchOptions:
    search_profile: SearchProfile = SearchProfile.FIXED_WINDOW
    top_k: ResultLimit = DEFAULT_RESULT_LIMIT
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

    def __post_init__(self) -> None:
        if self.top_k not in ALLOWED_RESULT_LIMITS:
            raise ValueError(f"top_k must be one of {ALLOWED_RESULT_LIMITS}")
        expected_pool_size = self.top_k * CANDIDATE_POOL_MULTIPLIER
        if self.candidate_pool_size != expected_pool_size:
            raise ValueError(
                f"candidate_pool_size must equal top_k * {CANDIDATE_POOL_MULTIPLIER} "
                f"({expected_pool_size})"
            )

        for field_name in (
            "candidate_intervals",
            "market_types",
            "asset_classes",
            "instrument_types",
            "product_forms",
            "include_symbols",
            "exclude_symbols",
        ):
            object.__setattr__(self, field_name, tuple(getattr(self, field_name)))

        if self.start_time_from is not None:
            _require_aware_datetime(self.start_time_from, "start_time_from")
        if self.end_time_to is not None:
            _require_aware_datetime(self.end_time_to, "end_time_to")
        if (
            self.start_time_from is not None
            and self.end_time_to is not None
            and self.end_time_to <= self.start_time_from
        ):
            raise ValueError("end_time_to must be later than start_time_from")

        for field_name in (
            "min_avg_quote_volume",
            "min_max_quote_volume",
            "min_total_quote_volume",
            "min_volume_spike_ratio",
        ):
            value = getattr(self, field_name)
            if value is not None:
                _require_finite(value, field_name)
                if value < 0:
                    raise ValueError(f"{field_name} must be non-negative")


@dataclass(frozen=True)
class WindowFeature:
    window_size: int
    dimension: int
    feature_version: str
    vector: tuple[float, ...]

    def __post_init__(self) -> None:
        if self.window_size not in SUPPORTED_WINDOW_SIZES:
            raise ValueError(f"unsupported window_size: {self.window_size}")
        expected_dimension = self.window_size * PER_CANDLE_FEATURE_COUNT
        if self.dimension != expected_dimension:
            raise ValueError(
                f"dimension must be {expected_dimension} for window_size={self.window_size}"
            )
        vector = tuple(self.vector)
        if len(vector) != self.dimension:
            raise ValueError(f"vector length must match dimension={self.dimension}")
        for value in vector:
            _require_finite(value, "vector value")
        object.__setattr__(self, "vector", vector)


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
class CandidateSegment:
    candidate_id: str
    listing: CandidateListingRecord
    interval: CandleInterval
    search_profile: SearchProfile
    window_size: int
    start_time: datetime
    end_time: datetime
    vector_distance: float
    candles: tuple[Candle, ...]
    price_change_pct: float | None = None
    volatility: float | None = None
    avg_quote_volume: float | None = None
    max_quote_volume: float | None = None
    total_quote_volume: float | None = None
    volume_spike_ratio: float | None = None
    volume_trend_slope: float | None = None

    def __post_init__(self) -> None:
        _require_aware_datetime(self.start_time, "start_time")
        _require_aware_datetime(self.end_time, "end_time")
        if self.end_time <= self.start_time:
            raise ValueError("end_time must be later than start_time")
        if self.window_size not in SUPPORTED_WINDOW_SIZES:
            raise ValueError(f"unsupported window_size: {self.window_size}")
        _require_finite(self.vector_distance, "vector_distance")
        candles = tuple(self.candles)
        if len(candles) != self.window_size:
            raise ValueError(
                f"candidate candle count must match window_size={self.window_size}"
            )
        step = interval_duration(self.interval)
        for index, candle in enumerate(candles):
            expected_open_time = self.start_time + step * index
            if candle.open_time != expected_open_time:
                raise ValueError(
                    "candidate candles must be contiguous and start at start_time"
                )
        object.__setattr__(self, "candles", candles)

    @property
    def symbol(self) -> str:
        return self.listing.symbol

    @property
    def market_type(self) -> str | None:
        return self.listing.market_type
