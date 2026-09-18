import re
from datetime import datetime, timedelta
from statistics import mean
from zoneinfo import ZoneInfo

from app.chart_interpretation.metadata.chart_metadata_types import (
    OcrTextCandidate,
    ParsedTimeTick,
)
from app.contracts.search import DateRange
from app.market_data.intervals import interval_duration
from app.shared.enums import CandleInterval

_TIME_AXIS_MIN_Y_RATIO = 0.55
_TIME_AXIS_MAX_Y_RATIO = 0.99
_TIME_AXIS_ROW_TOLERANCE_RATIO = 0.025
_CHART_LEFT_X_RATIO = 0.02
_CHART_RIGHT_X_RATIO = 0.86
_LEFT_EDGE_TICK_RATIO = 0.12


def visible_time_ticks(
    candidates: list[OcrTextCandidate],
    image_height: int,
    default_timezone: str,
) -> list[ParsedTimeTick]:
    timezone = ZoneInfo(default_timezone)
    date_candidates = [
        candidate
        for candidate in candidates
        if image_height * _TIME_AXIS_MIN_Y_RATIO
        <= candidate.center_y
        <= image_height * _TIME_AXIS_MAX_Y_RATIO
        and looks_like_time_tick(candidate.text)
        and _is_calendar_valid_time_tick(candidate.text, timezone)
    ]
    axis_candidates = _select_time_axis_row(date_candidates, image_height, timezone)
    ticks = _resolve_time_axis_candidates(axis_candidates, timezone)
    return _dedupe_time_ticks(ticks)


def looks_like_time_tick(text: str) -> bool:
    normalized = re.sub(
        r"(\d{4}[-./]\d{1,2}[-./]\d{2})(\d{2}:\d{2})", r"\1 \2", text.strip()
    )
    if not re.fullmatch(r"[\d\s./:-]+", normalized):
        return False
    if re.fullmatch(r"\d+(?:[.,]\d+)?\s*[KMBT]", normalized, flags=re.IGNORECASE):
        return False
    return bool(
        re.search(r"(?<!\d)(?:20\d{2}|\d{2})[-./]\d{1,2}[-./]\d{1,2}(?!\d)", normalized)
        or re.search(
            r"(?<!\d)\d{1,2}[-./]\d{1,2}(?:\s+\d{1,2}:\d{2})?(?!\d)", normalized
        )
        or re.fullmatch(r"\s*20\d{2}\s*", normalized)
    )


def _select_time_axis_row(
    candidates: list[OcrTextCandidate],
    image_height: int,
    timezone: ZoneInfo,
) -> list[OcrTextCandidate]:
    if len(candidates) <= 1:
        return candidates
    tolerance = max(4.0, image_height * _TIME_AXIS_ROW_TOLERANCE_RATIO)
    rows: list[list[OcrTextCandidate]] = []
    for candidate in sorted(candidates, key=lambda item: item.center_y):
        for row in rows:
            if (
                abs(candidate.center_y - mean(item.center_y for item in row))
                <= tolerance
            ):
                row.append(candidate)
                break
        else:
            rows.append([candidate])
    selected = max(
        rows,
        key=lambda row: (
            len(
                _resolve_time_axis_candidates(
                    sorted(row, key=lambda item: item.center_x),
                    timezone,
                )
            ),
            len(row),
            mean(item.confidence for item in row),
            mean(item.center_y for item in row),
        ),
    )
    return sorted(selected, key=lambda item: item.center_x)


def _is_calendar_valid_time_tick(text: str, timezone: ZoneInfo) -> bool:
    if _parse_time_tick(text, timezone, None) is not None:
        return True
    partial = _partial_time_tick_parts(text)
    if partial is None:
        return False
    month, day, hour, minute = partial
    return _safe_datetime(2000, month, day, hour, minute, timezone) is not None


def _resolve_time_axis_candidates(
    candidates: list[OcrTextCandidate],
    timezone: ZoneInfo,
) -> list[ParsedTimeTick]:
    if not candidates:
        return []
    explicit = [
        _parse_time_tick(candidate.text, timezone, None) for candidate in candidates
    ]
    anchor_index = next(
        (index for index, timestamp in enumerate(explicit) if timestamp is not None),
        None,
    )
    if anchor_index is None:
        return []

    timestamps: list[datetime | None] = [None] * len(candidates)
    timestamps[anchor_index] = explicit[anchor_index]
    for index in range(anchor_index + 1, len(candidates)):
        timestamps[index] = explicit[index] or _partial_timestamp_after(
            candidates[index].text,
            timestamps[index - 1],
            timezone,
        )
    for index in range(anchor_index - 1, -1, -1):
        timestamps[index] = explicit[index] or _partial_timestamp_before(
            candidates[index].text,
            timestamps[index + 1],
            timezone,
        )

    return [
        ParsedTimeTick(
            raw_text=candidate.text,
            timestamp=timestamp,
            confidence=candidate.confidence,
            center_x=candidate.center_x,
        )
        for candidate, timestamp in zip(candidates, timestamps, strict=True)
        if timestamp is not None
    ]


def _partial_timestamp_after(
    text: str, previous: datetime | None, timezone: ZoneInfo
) -> datetime | None:
    if previous is None:
        return None
    parts = _partial_time_tick_parts(text)
    if parts is None:
        return None
    month, day, hour, minute = parts
    year = previous.year
    timestamp = _safe_datetime(year, month, day, hour, minute, timezone)
    if timestamp is not None and timestamp < previous:
        timestamp = _safe_datetime(year + 1, month, day, hour, minute, timezone)
    return timestamp


def _partial_timestamp_before(
    text: str, following: datetime | None, timezone: ZoneInfo
) -> datetime | None:
    if following is None:
        return None
    parts = _partial_time_tick_parts(text)
    if parts is None:
        return None
    month, day, hour, minute = parts
    year = following.year
    timestamp = _safe_datetime(year, month, day, hour, minute, timezone)
    if timestamp is not None and timestamp > following:
        timestamp = _safe_datetime(year - 1, month, day, hour, minute, timezone)
    return timestamp


def _partial_time_tick_parts(text: str) -> tuple[int, int, int, int] | None:
    normalized = text.strip()
    # A clipped year such as '6-09-03' is not June 9. Only accept a
    # complete month/day label; never salvage a substring of a broken date.
    match = re.fullmatch(
        r"(\d{1,2})[-./](\d{1,2})(?:\s+(\d{1,2}):(\d{2}))?",
        normalized,
    )
    if not match:
        return None
    month, day, hour, minute = match.groups()
    return int(month), int(day), int(hour or 0), int(minute or 0)


def _parse_time_tick(
    text: str, timezone: ZoneInfo, year_hint: int | None
) -> datetime | None:
    normalized = re.sub(
        r"(\d{4}[-./]\d{1,2}[-./]\d{2})(\d{2}:\d{2})", r"\1 \2", text.strip()
    )
    full = re.fullmatch(
        r"(20\d{2})[-./](\d{1,2})[-./](\d{1,2})(?:\s*(\d{1,2}):(\d{2}))?",
        normalized,
    )
    if full:
        year, month, day, hour, minute = full.groups()
        return _safe_datetime(
            int(year),
            int(month),
            int(day),
            int(hour or 0),
            int(minute or 0),
            timezone,
        )

    short_year = re.fullmatch(
        r"(\d{2})[-./](\d{1,2})[-./](\d{1,2})(?:\s*(\d{1,2}):(\d{2}))?",
        normalized,
    )
    if short_year:
        year, month, day, hour, minute = short_year.groups()
        return _safe_datetime(
            2000 + int(year),
            int(month),
            int(day),
            int(hour or 0),
            int(minute or 0),
            timezone,
        )

    year_only = re.fullmatch(r"\s*(20\d{2})\s*", normalized)
    if year_only:
        return _safe_datetime(int(year_only.group(1)), 1, 1, 0, 0, timezone)

    partial = _partial_time_tick_parts(normalized)
    if partial and year_hint is not None:
        month, day, hour, minute = partial
        return _safe_datetime(
            year_hint,
            month,
            day,
            hour,
            minute,
            timezone,
        )
    return None


def _safe_datetime(
    year: int,
    month: int,
    day: int,
    hour: int,
    minute: int,
    timezone: ZoneInfo,
) -> datetime | None:
    try:
        return datetime(year, month, day, hour, minute, tzinfo=timezone)
    except ValueError:
        return None


def _dedupe_time_ticks(ticks: list[ParsedTimeTick]) -> list[ParsedTimeTick]:
    by_timestamp: dict[datetime, ParsedTimeTick] = {}
    for tick in ticks:
        previous = by_timestamp.get(tick.timestamp)
        if previous is None or tick.confidence > previous.confidence:
            by_timestamp[tick.timestamp] = tick
    return sorted(by_timestamp.values(), key=lambda item: item.timestamp)


def infer_visible_date_range(
    ticks: list[ParsedTimeTick],
    image_width: int,
    interval: CandleInterval | None = None,
    last_candle_x: float | None = None,
) -> DateRange | None:
    if len(ticks) < 2:
        return None

    full_ticks = [tick for tick in ticks if re.search(r"20\d{2}", tick.raw_text)]
    fit_ticks = full_ticks if len(full_ticks) >= 2 else ticks
    if len(fit_ticks) < 2:
        start_time = min(tick.timestamp for tick in ticks)
        end_time = max(tick.timestamp for tick in ticks)
        return (
            DateRange(start_time=start_time, end_time=end_time)
            if end_time > start_time
            else None
        )

    first = fit_ticks[0]
    last = fit_ticks[-1]
    x_delta = last.center_x - first.center_x
    if abs(x_delta) < 1:
        start_time = min(tick.timestamp for tick in ticks)
        end_time = max(tick.timestamp for tick in ticks)
        return (
            DateRange(start_time=start_time, end_time=end_time)
            if end_time > start_time
            else None
        )

    seconds_per_pixel = (last.timestamp - first.timestamp).total_seconds() / x_delta
    chart_left_x = image_width * _CHART_LEFT_X_RATIO
    chart_right_x = image_width * _CHART_RIGHT_X_RATIO
    inferred_start = first.timestamp - timedelta(
        seconds=(first.center_x - chart_left_x) * seconds_per_pixel
    )
    rightmost_tick_x = max(tick.center_x for tick in fit_ticks)
    uses_detected_candle_end = (
        last_candle_x is not None
        and max(chart_left_x, rightmost_tick_x) <= last_candle_x <= chart_right_x
    )
    end_x = chart_right_x
    if uses_detected_candle_end:
        assert last_candle_x is not None
        end_x = last_candle_x
    inferred_end = last.timestamp + timedelta(
        seconds=(end_x - last.center_x) * seconds_per_pixel
    )
    min_tick = min(tick.timestamp for tick in ticks)
    max_tick = max(tick.timestamp for tick in ticks)
    start_time = _round_to_interval_anchor(inferred_start, interval, min_tick)
    if first.center_x <= image_width * _LEFT_EDGE_TICK_RATIO and start_time < min_tick:
        start_time = min_tick
    else:
        start_time = min(min_tick, start_time)
    end_time = _round_to_interval_anchor(inferred_end, interval, max_tick)
    if not uses_detected_candle_end:
        end_time = max(max_tick, end_time)
    elif interval is not None:
        end_time += interval_duration(interval)
    if end_time <= start_time:
        return None
    return DateRange(start_time=start_time, end_time=end_time)


def infer_interval_from_date_range_and_candle_count(
    date_range: DateRange,
    candle_count: int | None,
) -> CandleInterval | None:
    if candle_count is None or candle_count <= 0:
        return None
    total_seconds = (date_range.end_time - date_range.start_time).total_seconds()
    if total_seconds <= 0:
        return None
    seconds_per_candle = total_seconds / candle_count
    intervals = {
        interval: interval_duration(interval).total_seconds()
        for interval in CandleInterval
    }
    return min(
        intervals, key=lambda interval: abs(intervals[interval] - seconds_per_candle)
    )


def inferred_interval_confidence(
    date_range: DateRange,
    candle_count: int | None,
    interval: CandleInterval,
    time_ticks: list[ParsedTimeTick],
) -> float:
    if candle_count is None or candle_count <= 0 or len(time_ticks) < 2:
        return 0.0
    observed_seconds = (
        date_range.end_time - date_range.start_time
    ).total_seconds() / candle_count
    interval_seconds = interval_duration(interval).total_seconds()
    if observed_seconds <= 0 or interval_seconds <= 0:
        return 0.0
    relative_error = abs(observed_seconds - interval_seconds) / interval_seconds
    fit_score = max(0.0, 1.0 - (relative_error / 0.35))
    tick_score = mean(tick.confidence for tick in time_ticks)
    return round(min(0.9, (fit_score * 0.65) + (tick_score * 0.35)), 4)


def _round_to_interval_anchor(
    value: datetime,
    interval: CandleInterval | None,
    anchor: datetime,
) -> datetime:
    if interval is not None:
        duration = interval_duration(interval)
        step_count = round((value - anchor) / duration)
        return anchor + (duration * step_count)
    return _round_to_nearest_hour(value)


def _round_to_nearest_hour(value: datetime) -> datetime:
    discard = timedelta(
        minutes=value.minute, seconds=value.second, microseconds=value.microsecond
    )
    value -= discard
    if discard >= timedelta(minutes=30):
        value += timedelta(hours=1)
    return value


__all__ = [
    "infer_interval_from_date_range_and_candle_count",
    "infer_visible_date_range",
    "inferred_interval_confidence",
    "looks_like_time_tick",
    "visible_time_ticks",
]
