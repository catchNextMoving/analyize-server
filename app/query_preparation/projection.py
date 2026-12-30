from dataclasses import dataclass
from math import log
from typing import Sequence

from app.candle_features.encoding import resample_series
from app.candle_features.models import CandleFeaturePoint
from app.market_data.models import Candle

_DB_DISPLAY_WICK_MIN_CHART_SPAN_RATIO = 0.05


@dataclass(frozen=True)
class _DbWickCandidate:
    value: float
    extension_ratio: float


def project_db_input_pattern(
    candles: list[Candle],
    target_window_size: int,
    *,
    interval_offsets: tuple[int, ...] = (),
) -> list[float]:
    close_levels = [log(candle.close) for candle in candles]
    display_levels = resample_series(
        close_levels, target_window_size, interval_offsets=interval_offsets
    )
    _apply_db_wicks(
        display_levels,
        candles=candles,
        source_length=interval_offsets[-1] + 1 if interval_offsets else len(candles),
        interval_offsets=interval_offsets,
        normalized_base=False,
    )
    return _normalize_levels(display_levels)


def project_feature_input_pattern(
    feature_vector: Sequence[float],
    *,
    image_points: Sequence[CandleFeaturePoint] = (),
) -> list[float]:
    """Use measured image geometry when available; ratios cannot locate prices."""
    if image_points and all(p.display_price_level is not None for p in image_points):
        return resample_series(
            [float(p.display_price_level) for p in image_points],
            len(feature_vector) // 4,
        )
    return [float(value) for value in feature_vector[0::4]]


def project_hybrid_input_pattern(
    *,
    candles: list[Candle],
    feature_vector: Sequence[float],
    detected_candle_count: int,
    interval_offsets: tuple[int, ...] = (),
) -> list[float]:
    price_levels = [float(value) for value in feature_vector[0::4]]
    if not price_levels:
        return []

    display_levels = list(price_levels)
    _apply_db_wicks(
        display_levels,
        candles=candles,
        source_length=max(detected_candle_count, len(candles)),
        interval_offsets=interval_offsets,
        normalized_base=True,
    )
    display_levels = _normalize_levels(display_levels)

    return display_levels


def _apply_db_wicks(
    display_levels: list[float],
    *,
    candles: list[Candle],
    source_length: int,
    interval_offsets: tuple[int, ...],
    normalized_base: bool,
) -> None:
    if not candles or not display_levels:
        return
    body_tops = [log(max(candle.open, candle.close)) for candle in candles]
    body_bottoms = [log(min(candle.open, candle.close)) for candle in candles]
    chart_span = max(body_tops) - min(body_bottoms)
    if chart_span <= 0:
        chart_span = max(log(candle.high) for candle in candles) - min(
            log(candle.low) for candle in candles
        )
    if chart_span <= 0:
        return

    candidates_by_target: dict[int, list[_DbWickCandidate]] = {}
    for source_index, candle in enumerate(candles):
        target_index = _resampled_index(
            interval_offsets[source_index] if interval_offsets else source_index,
            source_length,
            len(display_levels),
        )
        upper_extension = log(candle.high) - body_tops[source_index]
        lower_extension = body_bottoms[source_index] - log(candle.low)
        if upper_extension / chart_span >= _DB_DISPLAY_WICK_MIN_CHART_SPAN_RATIO:
            candidates_by_target.setdefault(target_index, []).append(
                _DbWickCandidate(
                    value=(
                        display_levels[target_index] + (upper_extension / chart_span)
                        if normalized_base
                        else log(candle.high)
                    ),
                    extension_ratio=upper_extension / chart_span,
                )
            )
        if lower_extension / chart_span >= _DB_DISPLAY_WICK_MIN_CHART_SPAN_RATIO:
            candidates_by_target.setdefault(target_index, []).append(
                _DbWickCandidate(
                    value=(
                        display_levels[target_index] - (lower_extension / chart_span)
                        if normalized_base
                        else log(candle.low)
                    ),
                    extension_ratio=lower_extension / chart_span,
                )
            )

    for target_index, candidates in candidates_by_target.items():
        strongest = max(
            candidates,
            key=lambda candidate: (
                candidate.extension_ratio,
                abs(candidate.value - display_levels[target_index]),
                candidate.value,
            ),
        )
        display_levels[target_index] = strongest.value


def _resampled_index(
    source_index: int,
    source_length: int,
    target_length: int,
) -> int:
    if source_length <= 1 or target_length <= 1:
        return 0
    return round(source_index * (target_length - 1) / (source_length - 1))


def _normalize_levels(levels: list[float]) -> list[float]:
    minimum = min(levels)
    maximum = max(levels)
    if maximum == minimum:
        return [0.5 for _level in levels]
    return [(level - minimum) / (maximum - minimum) for level in levels]
