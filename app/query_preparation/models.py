from dataclasses import dataclass

from app.candle_features.models import CandleFeaturePoint, WindowFeature
from app.contracts.search import WarningMessage
from app.market_data.models import Candle
from app.shared.enums import MissingFieldCode, QuerySourceType, SearchStatus


@dataclass(frozen=True)
class ResolvedQuerySource:
    source: QuerySourceType
    candles: list[Candle]
    image_points: list[CandleFeaturePoint]
    detected_candle_count: int
    missing_tail_intervals: int
    image_quality_score: float
    warnings: list[WarningMessage]
    native_close_levels: tuple[float, ...] = ()
    image_price_channels: tuple[tuple[float, ...], ...] = ()
    image_price_mask: tuple[bool, ...] = ()


@dataclass(frozen=True)
class PreparedQuery:
    candles: list[Candle]
    feature: WindowFeature
    display_price_levels: list[float]
    detected_candle_count: int
    extraction_confidence: float
    source: QuerySourceType
    warnings: list[WarningMessage]


@dataclass(frozen=True)
class PreparationFailure:
    status: SearchStatus
    query_source: QuerySourceType | None = None
    detected_candle_count: int | None = None
    window_size: int | None = None
    missing_fields: tuple[MissingFieldCode, ...] = ()
    warnings: tuple[WarningMessage, ...] = ()
