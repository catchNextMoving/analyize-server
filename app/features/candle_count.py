from datetime import timedelta
from math import ceil

from app.features.chart_metadata import ExtractedChartMetadata


def resolve_candle_count_estimate(
    metadata: ExtractedChartMetadata,
    pixel_candle_count_estimate: int | None,
    periodic_candle_count_estimate: int | None = None,
    temporal_candle_count_estimate: int | None = None,
) -> int | None:
    temporal_candle_count = (
        temporal_candle_count_estimate
        if temporal_candle_count_estimate is not None
        else temporal_candle_count_estimate_from_metadata(metadata)
    )
    badge_count = metadata.candle_count_hint
    if badge_count is not None and _count_is_plausible(
        badge_count,
        temporal_candle_count,
    ):
        return badge_count
    if (
        periodic_candle_count_estimate is not None
        and _count_is_plausible(
            periodic_candle_count_estimate,
            temporal_candle_count,
        )
    ):
        if temporal_candle_count is None:
            return periodic_candle_count_estimate
        return round(
            (periodic_candle_count_estimate * 0.65)
            + (temporal_candle_count * 0.35)
        )
    if temporal_candle_count is None:
        return pixel_candle_count_estimate
    if pixel_candle_count_estimate is None:
        return temporal_candle_count

    ratio = pixel_candle_count_estimate / max(1, temporal_candle_count)
    if 0.65 <= ratio <= 1.35:
        return round(
            (temporal_candle_count * 0.65)
            + (pixel_candle_count_estimate * 0.35)
        )
    return temporal_candle_count


def temporal_candle_count_estimate_from_metadata(
    metadata: ExtractedChartMetadata,
) -> int | None:
    if metadata.interval is None or metadata.date_range is None:
        return None

    if metadata.date_range_is_inferred and len(metadata.visible_time_ticks) < 2:
        return None

    if metadata.interval.value == "1d" and metadata.asset_class != "crypto":
        return _inclusive_weekday_count(
            metadata.date_range.start_time,
            metadata.date_range.end_time,
        )

    interval_days = {
        "1d": 1,
        "3d": 3,
        "1w": 7,
    }.get(metadata.interval.value)
    if interval_days is None:
        return None

    duration_seconds = (
        metadata.date_range.end_time - metadata.date_range.start_time
    ).total_seconds()
    if duration_seconds <= 0:
        return None
    duration_days = duration_seconds / (24 * 60 * 60)
    return max(1, ceil(duration_days / interval_days) + 1)


def _count_is_plausible(count: int, temporal_count: int | None) -> bool:
    if count <= 0:
        return False
    if temporal_count is None:
        return True
    ratio = count / max(1, temporal_count)
    return 0.65 <= ratio <= 1.35


def _inclusive_weekday_count(start_time, end_time) -> int:
    start_date = start_time.date()
    end_date = end_time.date()
    if end_date < start_date:
        return 0
    return sum(
        1
        for offset in range((end_date - start_date).days + 1)
        if (start_date + timedelta(days=offset)).weekday() < 5
    )
