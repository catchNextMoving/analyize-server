from dataclasses import replace

import cv2
import numpy as np
import pytest

from app.chart_interpretation.image import full_frame_price_track as reader
from app.chart_interpretation.image.candle_sequence import CandleSequence, PixelCandle
from app.chart_interpretation.image.chart_region import ChartRegion


@pytest.mark.parametrize(
    "case",
    [
        "continuous",
        "unreadable_join",
        "different_scale",
        "two_panes",
        "faint_divider",
        "ambiguous_run",
        "neighboring_smooth_prices",
    ],
)
def test_widening_requires_one_price_track_across_the_original_crop(case):
    image = np.full((250, 490, 3), 40, dtype=np.uint8)
    region = ChartRegion(0, 240, 120, 480)
    candles = []
    for i in range(44):
        middle = 100 if case != "neighboring_smooth_prices" else 100 - i // 2
        candles.append(
            PixelCandle(
                12 + 10 * i,
                middle,
                middle + 5,
                middle - 6,
                middle + 12,
                i % 2 == 0 or case == "neighboring_smooth_prices",
            )
        )
    if case == "unreadable_join":
        neighbor = candles[12]
        candles[11] = PixelCandle(
            candles[11].x,
            neighbor.open,
            neighbor.open + 66,
            neighbor.high,
            neighbor.open + 70,
            False,
        )
    elif case == "different_scale":
        for i, c in enumerate(candles[:17]): candles[i] = replace(c, body_top=c.body_top+62, body_bottom=c.body_bottom+62, high=c.high+62, low=c.low+62)  # fmt: skip # noqa: E701
    elif case == "two_panes": cv2.line(image, (180, 0), (180, 249), (135, 140, 130), 2)  # fmt: skip # noqa: E701
    elif case == "faint_divider": cv2.line(image, (180, 0), (180, 249), (55, 55, 55), 4)  # fmt: skip # noqa: E701
    elif case == "ambiguous_run":
        candles[4] = replace(candles[4], body_bottom=164, low=171, bullish=False)
        candles[7] = replace(candles[7], body_bottom=165, low=172, bullish=False)
    wider = CandleSequence(tuple(candles), 10, 12)
    current = CandleSequence(
        tuple(replace(c, x=c.x - region.x_start) for c in candles[12:]), 10, 12
    )
    result = reader.full_frame_price_track(np, image, region, current, lambda: wider)
    if case == "continuous": assert result is wider  # fmt: skip # noqa: E701
    elif case == "unreadable_join":
        assert result.candles[11] is None
        assert result.candles[:11] == wider.candles[:11]
        assert result.candles[12:] == wider.candles[12:]
    else: assert result is None  # fmt: skip # noqa: E701
