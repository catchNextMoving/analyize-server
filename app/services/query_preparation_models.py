from dataclasses import dataclass

from app.domain.enums import QuerySourceType, SearchStatus
from app.domain.models import Candle, CandleFeaturePoint, WindowFeature
from app.schemas.analysis import WarningMessage


@dataclass(frozen=True)
class ResolvedQuerySource:
    source: QuerySourceType
    candles: list[Candle]
    image_points: list[CandleFeaturePoint]
    detected_candle_count: int
    missing_tail_intervals: int
    image_quality_score: float
    warnings: list[WarningMessage]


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
    missing_fields: tuple[str, ...] = ()
    warnings: tuple[WarningMessage, ...] = ()
