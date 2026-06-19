from dataclasses import dataclass
from datetime import datetime

from app.domain.enums import CandleInterval, DistanceMetric


SUPPORTED_WINDOW_SIZES = (12, 24, 48, 96)
WINDOW_STRIDES = {
    12: 4,
    24: 8,
    48: 16,
    96: 32,
}
PER_CANDLE_FEATURE_COUNT = 4
FEATURE_VERSION = "embedding_v1"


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
class SearchOptions:
    top_k: int = 1500
    distance_metric: DistanceMetric = DistanceMetric.L2
    min_quote_volume: float | None = None
    exclude_symbols: tuple[str, ...] = ()


@dataclass(frozen=True)
class WindowFeature:
    window_size: int
    dimension: int
    feature_version: str
    vector: list[float]


@dataclass(frozen=True)
class CandidateSegment:
    candidate_id: str
    symbol: str
    interval: CandleInterval
    window_size: int
    start_time: datetime
    end_time: datetime
    vector_distance: float
    candles: list[Candle]
