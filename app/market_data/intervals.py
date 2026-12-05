from datetime import timedelta
from itertools import pairwise

from app.market_data.models import Candle
from app.shared.enums import CandleInterval

_INTERVAL_DURATIONS: dict[CandleInterval, timedelta] = {
    CandleInterval.FIVE_MINUTES: timedelta(minutes=5),
    CandleInterval.FIFTEEN_MINUTES: timedelta(minutes=15),
    CandleInterval.THIRTY_MINUTES: timedelta(minutes=30),
    CandleInterval.ONE_HOUR: timedelta(hours=1),
    CandleInterval.FOUR_HOURS: timedelta(hours=4),
    CandleInterval.ONE_DAY: timedelta(days=1),
    CandleInterval.THREE_DAYS: timedelta(days=3),
    CandleInterval.ONE_WEEK: timedelta(weeks=1),
}


def interval_duration(interval: CandleInterval) -> timedelta:
    return _INTERVAL_DURATIONS[interval]


def has_contiguous_opens(candles: list[Candle], interval: CandleInterval) -> bool:
    step = interval_duration(interval)
    return all(
        right.open_time - left.open_time == step for left, right in pairwise(candles)
    )
