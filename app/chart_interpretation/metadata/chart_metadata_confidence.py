from statistics import mean

from app.chart_interpretation.metadata.chart_metadata_types import (
    OcrTextCandidate,
    ParsedTimeTick,
)
from app.contracts.search import DateRange

_SYMBOL_CONFIDENCE_WEIGHT = 0.35
_INTERVAL_CONFIDENCE_WEIGHT = 0.25
_TICK_CONFIDENCE_WEIGHT = 0.25
_RANGE_CONFIDENCE_WEIGHT = 0.15


def metadata_confidence(
    symbol_candidates: list[OcrTextCandidate],
    interval_candidates: list[OcrTextCandidate],
    time_ticks: list[ParsedTimeTick],
    date_range: DateRange | None,
) -> float:
    symbol_score = symbol_candidates[0].confidence if symbol_candidates else 0.0
    interval_score = interval_candidates[0].confidence if interval_candidates else 0.0
    tick_score = min(1.0, len(time_ticks) / 3)
    if time_ticks:
        tick_score *= mean(tick.confidence for tick in time_ticks)
    range_score = 1.0 if date_range is not None else 0.0
    return round(
        (symbol_score * _SYMBOL_CONFIDENCE_WEIGHT)
        + (interval_score * _INTERVAL_CONFIDENCE_WEIGHT)
        + (tick_score * _TICK_CONFIDENCE_WEIGHT)
        + (range_score * _RANGE_CONFIDENCE_WEIGHT),
        4,
    )


__all__ = ["metadata_confidence"]
