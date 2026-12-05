from dataclasses import dataclass, field
from datetime import datetime
from math import isfinite
from typing import Literal

from app.candle_features.models import SUPPORTED_WINDOW_SIZES, WindowFeature
from app.market_data.intervals import interval_duration
from app.market_data.models import CandidateListingRecord, Candle
from app.shared.enums import CandleInterval, DistanceMetric, ProductForm, SearchProfile
from app.shared.limits import (
    ALLOWED_RESULT_LIMITS,
    CANDIDATE_POOL_MULTIPLIER,
    DEFAULT_RESULT_LIMIT,
    ResultLimit,
)
from app.shared.validation import require_aware_datetime, require_finite


@dataclass(frozen=True)
class RankingWeights:
    price_shape: float = 0.3
    candle_shape: float = 0.3
    wick: float = 0.2
    volume_pattern: float = 0.15
    volatility: float = 0.05

    @property
    def volume_price_share(self) -> float:
        if not self.volume_pattern: return 0.0  # fmt: skip # noqa: E701
        return min(
            1.0,
            (self.price_shape + self.candle_shape + self.wick) / self.volume_pattern,
        )

    def __post_init__(self) -> None:
        values = (
            self.price_shape,
            self.candle_shape,
            self.wick,
            self.volume_pattern,
            self.volatility,
        )
        if any(not isfinite(value) or value < 0 for value in values):
            raise ValueError("rerank weights must be finite and non-negative")
        if not any(value > 0 for value in values):
            raise ValueError("at least one rerank weight must be greater than zero")


@dataclass(frozen=True)
class QueryWindowExclusion:
    """Trusted source identity; overlap spans spot/futures of the same symbol.

    market_type records source provenance, not a restriction on excluded markets.
    """

    symbol: str
    exchange: str
    market_type: str | None
    interval: CandleInterval
    start_time: datetime
    end_time: datetime

    def __post_init__(self) -> None:
        for field_name in ("symbol", "exchange"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} must be a nonempty identity")
            object.__setattr__(self, field_name, value.strip().upper())
        if self.market_type is not None:
            object.__setattr__(self, "market_type", self.market_type.strip().upper())
        object.__setattr__(self, "interval", CandleInterval(self.interval))
        require_aware_datetime(self.start_time, "start_time")
        require_aware_datetime(self.end_time, "end_time")
        if self.end_time <= self.start_time:
            raise ValueError("end_time must be later than start_time")


@dataclass(frozen=True)
class ChannelPattern:
    """V2 retrieval values derived from the trusted input and effective weights."""

    channel: Literal["wick", "volume_pattern", "chart_price", "weighted"]
    columns: tuple[tuple[float, ...], ...]
    weights: RankingWeights | None = None
    quote_pattern: tuple[float, ...] | None = None
    log_price_std: float | None = None
    log_close_pattern: tuple[float, ...] | None = None
    measured_image: bool = False
    turnover_cdf: tuple[float, ...] | None = None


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
    query_window_exclusion: QueryWindowExclusion | None = None
    min_avg_quote_volume: float | None = None
    min_max_quote_volume: float | None = None
    min_total_quote_volume: float | None = None
    min_volume_spike_ratio: float | None = None
    channel_pattern: ChannelPattern | None = None

    def __post_init__(self) -> None:
        if self.query_window_exclusion is not None and not isinstance(
            self.query_window_exclusion, QueryWindowExclusion
        ):
            raise ValueError("query_window_exclusion must be a QueryWindowExclusion")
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

        for field_name in ("asset_classes", "instrument_types"):
            values = tuple(value.strip().lower() for value in getattr(self, field_name))
            if any(not value for value in values):
                raise ValueError(f"{field_name} must not contain blank values")
            object.__setattr__(self, field_name, values)
        object.__setattr__(
            self,
            "product_forms",
            tuple(ProductForm(value.strip().lower()) for value in self.product_forms),
        )

        if self.start_time_from is not None:
            require_aware_datetime(self.start_time_from, "start_time_from")
        if self.end_time_to is not None:
            require_aware_datetime(self.end_time_to, "end_time_to")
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
                require_finite(value, field_name)
                if value < 0:
                    raise ValueError(f"{field_name} must be non-negative")


@dataclass(frozen=True)
class CandidateNeighborhood:
    candles: tuple[Candle, ...]
    options: SearchOptions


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
    persisted_feature: WindowFeature | None = None
    neighborhood: CandidateNeighborhood | None = field(
        default=None, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        require_aware_datetime(self.start_time, "start_time")
        require_aware_datetime(self.end_time, "end_time")
        if self.end_time <= self.start_time:
            raise ValueError("end_time must be later than start_time")
        if self.window_size not in SUPPORTED_WINDOW_SIZES:
            raise ValueError(f"unsupported window_size: {self.window_size}")
        require_finite(self.vector_distance, "vector_distance")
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
        if self.persisted_feature is not None:
            if self.persisted_feature.window_size != self.window_size:
                raise ValueError("persisted feature window size must match candidate")

    @property
    def symbol(self) -> str:
        return self.listing.symbol

    @property
    def market_type(self) -> str | None:
        return self.listing.market_type


@dataclass(frozen=True)
class PartialHistoryCandidates:
    """Verified windows from an incomplete scan, for ordinary candidate reranking."""

    candidates: list[CandidateSegment]
