from datetime import datetime, timedelta, timezone

import pytest

from app.domain.models import Candle
from app.features.input_pattern_projection import (
    project_db_input_pattern,
    project_feature_input_pattern,
    project_hybrid_input_pattern,
)


def _candle(
    index: int,
    *,
    open_price: float,
    close_price: float,
    high_price: float,
    low_price: float,
) -> Candle:
    start = datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(hours=index)
    return Candle(
        open_time=start,
        close_time=start + timedelta(hours=1),
        open=open_price,
        high=high_price,
        low=low_price,
        close=close_price,
        volume=100.0,
    )


def test_db_projection_chooses_strongest_wick_when_source_candles_share_bin() -> None:
    candles = [
        _candle(
            0,
            open_price=100.0,
            close_price=101.0,
            high_price=150.0,
            low_price=99.9,
        ),
        _candle(
            1,
            open_price=101.0,
            close_price=102.0,
            high_price=102.1,
            low_price=90.0,
        ),
        _candle(
            2,
            open_price=102.0,
            close_price=103.0,
            high_price=103.1,
            low_price=101.9,
        ),
    ]

    display_levels = project_db_input_pattern(candles, target_window_size=2)

    assert display_levels[0] == 1.0
    assert display_levels[1] == 0.0


def test_hybrid_projection_applies_ratio_wicks_only_to_image_tail() -> None:
    candles = [
        _candle(
            index,
            open_price=100.0 + index,
            close_price=100.5 + index,
            high_price=100.6 + index,
            low_price=99.9 + index,
        )
        for index in range(4)
    ]
    feature_vector: list[float] = []
    for index, price_level in enumerate([0.0, 0.2, 0.4, 0.6, 0.7, 0.8]):
        lower_wick = 0.9 if index == 1 else 0.1
        upper_wick = 0.9 if index == 5 else 0.1
        feature_vector.extend([price_level, 0.1, upper_wick, lower_wick])

    display_levels = project_hybrid_input_pattern(
        candles=candles,
        feature_vector=feature_vector,
        detected_candle_count=6,
    )

    assert display_levels[5] == 1.0
    assert display_levels[1] == pytest.approx(0.205)
    assert 0.0 not in display_levels[1:]


def test_db_projection_preserves_wicks_when_body_prices_are_flat() -> None:
    candles = [
        _candle(
            0,
            open_price=100.0,
            close_price=100.0,
            high_price=110.0,
            low_price=99.0,
        ),
        _candle(
            1,
            open_price=100.0,
            close_price=100.0,
            high_price=101.0,
            low_price=90.0,
        ),
        _candle(
            2,
            open_price=100.0,
            close_price=100.0,
            high_price=102.0,
            low_price=98.0,
        ),
    ]

    display_levels = project_db_input_pattern(candles, target_window_size=3)

    assert max(display_levels) == 1.0
    assert min(display_levels) == 0.0
    assert display_levels != [0.5, 0.5, 0.5]


def test_db_input_pattern_uses_absolute_wick_size_for_display() -> None:
    candles: list[Candle] = []
    for index in range(12):
        open_price = 20.0 + (index * 2.0)
        close_price = open_price + 0.1
        high_price = close_price + 0.2
        low_price = open_price - (0.5 if index == 2 else 0.2)
        if index == 9:
            high_price = 60.0
        candles.append(
            _candle(
                index,
                open_price=open_price,
                close_price=close_price,
                high_price=high_price,
                low_price=low_price,
            )
        )

    display_levels = project_db_input_pattern(candles, target_window_size=12)

    assert display_levels[9] == 1.0
    assert display_levels[2] > display_levels[1]
    assert abs(display_levels[2] - display_levels[1]) < 0.1
    assert abs(display_levels[3] - display_levels[2]) < 0.1


def test_input_pattern_projection_preserves_unique_major_upper_wick() -> None:
    feature_vector: list[float] = []
    for index in range(48):
        feature_vector.extend([index / 47, 0.1, 0.1, 0.1])
    feature_vector[(24 * 4) + 1] = 0.02
    feature_vector[(24 * 4) + 2] = 0.8

    display_levels = project_feature_input_pattern(tuple(feature_vector))

    assert display_levels[24] == 1.0
    assert (
        max(value for index, value in enumerate(display_levels) if index != 24) <= 0.82
    )
    assert display_levels[-1] == 0.82


def test_input_pattern_projection_deduplicates_adjacent_major_wick_bins() -> None:
    feature_vector: list[float] = []
    for index in range(48):
        feature_vector.extend([index / 47, 0.1, 0.1, 0.1])
    feature_vector[(24 * 4) + 2] = 0.8
    feature_vector[(25 * 4) + 2] = 0.78
    feature_vector[(8 * 4) + 2] = 0.66

    display_levels = project_feature_input_pattern(tuple(feature_vector))

    assert display_levels[24] == 1.0
    assert display_levels[25] <= 0.82
    assert display_levels[8] < 1.0


def test_input_pattern_projection_does_not_promote_low_price_wick_as_global_high() -> (
    None
):
    feature_vector: list[float] = []
    for index in range(48):
        feature_vector.extend([index / 47, 0.1, 0.1, 0.1])
    feature_vector[(8 * 4) + 2] = 0.80
    feature_vector[(40 * 4) + 2] = 0.78

    display_levels = project_feature_input_pattern(tuple(feature_vector))

    assert display_levels[8] < 1.0
    assert display_levels[40] == 1.0
    assert [index for index, value in enumerate(display_levels) if value == 1.0] == [40]
