from dataclasses import dataclass
from math import log
from statistics import median
from typing import Sequence

from app.domain.models import Candle
from app.features.candle_window import resample_series


_SIGNIFICANT_WICK_MIN_RATIO = 0.65
_SIGNIFICANT_WICK_BASELINE_MARGIN = 0.20
_SIGNIFICANT_WICK_CHANNEL_MARGIN = 0.20
_SIGNIFICANT_WICK_DOMINANT_MARGIN = 0.10
_WICK_AWARE_BASE_FLOOR = 0.18
_WICK_AWARE_BASE_CEILING = 0.82
_DB_DISPLAY_WICK_MIN_CHART_SPAN_RATIO = 0.05


@dataclass(frozen=True)
class _DbWickCandidate:
    value: float
    extension_ratio: float


def project_db_input_pattern(
    candles: list[Candle],
    target_window_size: int,
) -> list[float]:
    close_levels = [log(candle.close) for candle in candles]
    display_levels = resample_series(close_levels, target_window_size)
    _apply_db_wicks(
        display_levels,
        candles=candles,
        source_length=len(candles),
        normalized_base=False,
    )
    return _normalize_levels(display_levels)


def project_feature_input_pattern(
    feature_vector: Sequence[float],
) -> list[float]:
    return _project_feature_wicks(feature_vector)


def project_hybrid_input_pattern(
    *,
    candles: list[Candle],
    feature_vector: Sequence[float],
    detected_candle_count: int,
) -> list[float]:
    price_levels = [float(value) for value in feature_vector[0::4]]
    if not price_levels:
        return []

    display_levels = list(price_levels)
    _apply_db_wicks(
        display_levels,
        candles=candles,
        source_length=max(detected_candle_count, len(candles)),
        normalized_base=True,
    )
    display_levels = _normalize_levels(display_levels)

    tail_start = min(
        len(display_levels),
        _resampled_index(
            len(candles),
            max(detected_candle_count, len(candles) + 1),
            len(display_levels),
        ),
    )
    return _project_feature_wicks(
        feature_vector,
        base_levels=display_levels,
        allowed_wick_indices=set(range(tail_start, len(display_levels))),
    )


def _apply_db_wicks(
    display_levels: list[float],
    *,
    candles: list[Candle],
    source_length: int,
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
            source_index,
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


def _project_feature_wicks(
    feature_vector: Sequence[float],
    *,
    base_levels: list[float] | None = None,
    allowed_wick_indices: set[int] | None = None,
) -> list[float]:
    price_levels = [float(value) for value in feature_vector[0::4]]
    signed_bodies = [abs(float(value)) for value in feature_vector[1::4]]
    upper_wicks = [float(value) for value in feature_vector[2::4]]
    lower_wicks = [float(value) for value in feature_vector[3::4]]
    display_base = list(base_levels) if base_levels is not None else list(price_levels)
    if len(display_base) != len(price_levels):
        raise ValueError("base levels must match feature point count")
    upper_baseline = float(median(upper_wicks)) if upper_wicks else 0.0
    lower_baseline = float(median(lower_wicks)) if lower_wicks else 0.0

    upper_candidates = {
        index
        for index, value in enumerate(upper_wicks)
        if (allowed_wick_indices is None or index in allowed_wick_indices)
        and _is_significant_wick(
            value,
            baseline=upper_baseline,
            body=signed_bodies[index],
            opposite_wick=lower_wicks[index],
        )
    }
    lower_candidates = {
        index
        for index, value in enumerate(lower_wicks)
        if (allowed_wick_indices is None or index in allowed_wick_indices)
        and _is_significant_wick(
            value,
            baseline=lower_baseline,
            body=signed_bodies[index],
            opposite_wick=upper_wicks[index],
        )
    }
    upper_extremes = _dominant_wick_indices(
        upper_wicks,
        upper_candidates,
        price_levels=price_levels,
        is_upper=True,
    )
    lower_extremes = _dominant_wick_indices(
        lower_wicks,
        lower_candidates,
        price_levels=price_levels,
        is_upper=False,
    )
    if not upper_extremes and not lower_extremes:
        return display_base

    floor = _WICK_AWARE_BASE_FLOOR if lower_extremes else 0.0
    ceiling = _WICK_AWARE_BASE_CEILING if upper_extremes else 1.0
    display_levels = [floor + (value * (ceiling - floor)) for value in display_base]
    for index in upper_extremes:
        display_levels[index] = 1.0
    for index in lower_extremes:
        display_levels[index] = 0.0
    return display_levels


def _dominant_wick_indices(
    values: list[float],
    candidates: set[int],
    *,
    price_levels: list[float],
    is_upper: bool,
) -> set[int]:
    if not candidates:
        return set()
    extreme_scores = {
        index: values[index]
        + (price_levels[index] if is_upper else 1.0 - price_levels[index])
        for index in candidates
    }
    dominant_floor = max(extreme_scores.values()) - _SIGNIFICANT_WICK_DOMINANT_MARGIN
    filtered = sorted(
        index for index in candidates if extreme_scores[index] >= dominant_floor
    )
    groups: list[list[int]] = []
    for index in filtered:
        if not groups or index > groups[-1][-1] + 1:
            groups.append([index])
        else:
            groups[-1].append(index)
    return {max(group, key=lambda index: values[index]) for group in groups}


def _is_significant_wick(
    value: float,
    *,
    baseline: float,
    body: float,
    opposite_wick: float,
) -> bool:
    return (
        value >= _SIGNIFICANT_WICK_MIN_RATIO
        and value >= baseline + _SIGNIFICANT_WICK_BASELINE_MARGIN
        and value >= max(body, opposite_wick) + _SIGNIFICANT_WICK_CHANNEL_MARGIN
    )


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
